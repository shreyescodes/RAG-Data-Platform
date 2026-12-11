"""Benchmark each candidate end to end: native model server, real pipeline, micro-benchmark.

The backend and PostgreSQL run in Docker (`docker compose up -d db backend`,
then `python -m app.cli seed` once). The model server runs natively on the
Apple GPU and the backend reaches it through `host.docker.internal`.

Usage, from `training/`:

    uv run python -m bench.runner stack                         # start db + backend with eval/
    uv run python -m bench.runner prompts                       # once: save the SQL prompts
    uv run python -m bench.runner run --server mlx_lm --runs 3  # every candidate
    uv run python -m bench.runner run --server llama_cpp --runs 1 --structured-output json_schema

Each run starts a fresh server, runs `eval.run --sql-only` inside the backend
container against it, then streams the saved prompts at it (prompt mode only),
then stops it and records its peak memory. Results land in `bench/out/`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import shlex
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bench import environment, micro
from bench.candidates import CANDIDATES, MODELS_DIR, REPO_ROOT, Candidate, get
from bench.server import (
    DEFAULT_PORT,
    SERVER_KINDS,
    ManagedServer,
    ServerHandle,
    ServerKind,
    ServerSpec,
    llama_spec,
    mlx_spec,
)

logger = logging.getLogger(__name__)

OUT_DIR = Path(__file__).with_name("out")
PROMPTS = OUT_DIR / "prompts.jsonl"
CASES = REPO_ROOT / "backend" / "eval" / "cases.json"
COMPOSE_FILES = (REPO_ROOT / "docker-compose.yml", Path(__file__).with_name("compose.bench.yml"))
CONTAINER_DIR = "/tmp/bench"  # noqa: S108 - inside the backend container
STUB_PORT = 9100
STRUCTURED_OUTPUTS = ("prompt", "json_schema")

Runner = Callable[..., Any]


def compose(*args: str) -> list[str]:
    files = [part for path in COMPOSE_FILES for part in ("-f", str(path))]
    return ["docker", "compose", *files, *args]


def exec_in_backend(env: Mapping[str, str], argv: Sequence[str]) -> list[str]:
    flags = [part for key, value in env.items() for part in ("-e", f"{key}={value}")]
    return compose("exec", "-T", *flags, "backend", *argv)


def eval_argv(name: str, *, only: Sequence[str] = (), prompts_out: str | None = None) -> list[str]:
    argv = ["python", "-m", "eval.run", "--sql-only", "--pause", "0"]
    argv += ["--out", f"{CONTAINER_DIR}/{name}.md"]
    if only:
        argv += ["--only", *only]
    if prompts_out:
        argv += ["--prompts-out", prompts_out]
    return argv


def model_env(base_url: str, model: str, structured_output: str) -> dict[str, str]:
    """Point the backend at a local server. The hosted key is blanked so it is never sent."""
    return {
        "LLM_BASE_URL": base_url,
        "LLM_MODEL": model,
        "LLM_API_KEY": "",
        "LLM_FALLBACK_MODEL": "",
        "LLM_STRUCTURED_OUTPUT": structured_output,
    }


def accuracy_ids(cases: Path = CASES) -> list[str]:
    items = json.loads(cases.read_text(encoding="utf-8"))
    return [c["id"] for c in items if c.get("kind", "accuracy") == "accuracy"]


def dump_prompts(runner: Runner = subprocess.run, dest: Path = PROMPTS) -> Path:
    """Save the 50 SQL prompts, using the load-test stub LLM so no model is needed.

    Retrieval does not depend on the model, so the prompts are the same for every
    candidate. Caches are off so every case reaches the model and is recorded.
    """
    env = model_env(f"http://127.0.0.1:{STUB_PORT}/v1", "stub", "prompt")
    env |= {"LLM_CACHE_ENABLED": "false", "SEMANTIC_CACHE_ENABLED": "false"}
    target = f"{CONTAINER_DIR}/prompts.jsonl"
    probe = f"import urllib.request as u; u.urlopen('http://127.0.0.1:{STUB_PORT}/v1/models')"
    script = "; ".join(
        [
            f"python -m eval.stub_llm --port {STUB_PORT} --delay 0 >/dev/null 2>&1 & stub=$!",
            f"for i in $(seq 60); do python -c {shlex.quote(probe)} 2>/dev/null && break; "
            "sleep 0.5; done",
            shlex.join(eval_argv("prompts", only=accuracy_ids(), prompts_out=target)),
            "kill $stub",
        ]
    )
    # eval.run exits 1 here (the stub's SQL is not meant to be right); only the prompts matter.
    runner(exec_in_backend(env, ["sh", "-c", script]), check=False)
    dest.parent.mkdir(parents=True, exist_ok=True)
    runner(compose("cp", f"backend:{target}", str(dest)), check=True)
    count = len(micro.load_prompts(dest))
    expected = len(accuracy_ids())
    if count != expected:
        raise SystemExit(f"saved {count} prompts, expected {expected}")
    return dest


@dataclass(frozen=True)
class RunPlan:
    candidate: Candidate
    kind: ServerKind
    structured_output: str
    number: int

    @property
    def name(self) -> str:
        return f"{self.kind}-{self.candidate.key}-{self.structured_output}-run{self.number}"

    def directory(self, out: Path = OUT_DIR) -> Path:
        return out / self.kind / self.candidate.key / self.structured_output / f"run-{self.number}"


def gguf_path(candidate: Candidate, models_dir: Path = MODELS_DIR) -> Path:
    return models_dir / f"{candidate.key}-Q4_K_M.gguf"


def server_spec(
    plan: RunPlan, models_dir: Path = MODELS_DIR, port: int = DEFAULT_PORT
) -> ServerSpec:
    if plan.kind == "mlx_lm":
        return mlx_spec(plan.candidate, models_dir, port)
    return llama_spec(plan.candidate, gguf_path(plan.candidate, models_dir), port)


def container_url(spec: ServerSpec) -> str:
    return f"http://host.docker.internal:{spec.port}/v1"


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, default=str) + "\n", encoding="utf-8")


def bench_once(
    plan: RunPlan,
    prompts: Sequence[micro.Prompt],
    *,
    out: Path = OUT_DIR,
    models_dir: Path = MODELS_DIR,
    runner: Runner = subprocess.run,
    server_factory: Callable[[ServerSpec, Path], ServerHandle] = ManagedServer,
    micro_run: Callable[..., list[micro.Sample]] = micro.run,
) -> Path:
    spec = server_spec(plan, models_dir)
    run_dir = plan.directory(out)
    run_dir.mkdir(parents=True, exist_ok=True)
    env = model_env(container_url(spec), spec.model_name, plan.structured_output)

    with server_factory(spec, run_dir / "server.log") as server:
        ready_s = server.wait_ready()
        logger.info("%s: server ready in %.1fs; running the evaluation", plan.name, ready_s)
        runner(exec_in_backend(env, eval_argv(plan.name)), check=False)
        source = f"backend:{CONTAINER_DIR}/{plan.name}.json"
        runner(compose("cp", source, str(run_dir / "eval.json")), check=True)
        samples: list[micro.Sample] = []
        if plan.structured_output == "prompt":
            logger.info("%s: micro-benchmark over %d prompts", plan.name, len(prompts))
            samples = micro_run(spec.base_url, spec.model_name, prompts)
    _write_json(
        run_dir / "micro.json",
        {"summary": micro.summarise(samples), "samples": [s.as_dict() for s in samples]},
    )
    _write_json(
        run_dir / "server.json",
        {
            "kind": spec.kind,
            "model_name": spec.model_name,
            "command": [Path(spec.command[0]).name, *spec.command[1:]],
            "ready_s": round(ready_s, 2),
            "peak_memory_bytes": server.peak_memory_bytes(),
        },
    )
    return run_dir


def record_context(out: Path, *, plans: Sequence[RunPlan]) -> None:
    date = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    context = {
        "date": date,
        "machine": environment.machine(),
        "tools": environment.tools(),
        "commit": environment.commit(),
        "on_battery": environment.on_battery(),
        "runs": [p.name for p in plans],
    }
    out.mkdir(parents=True, exist_ok=True)
    _write_json(out / f"context-{date.replace(':', '')}.json", context)


def plan_runs(
    candidates: Sequence[Candidate], kind: ServerKind, structured_output: str, runs: int
) -> list[RunPlan]:
    return [
        RunPlan(candidate, kind, structured_output, number)
        for candidate in candidates
        for number in range(1, runs + 1)
    ]


def main(argv: list[str] | None = None, *, sleep: Callable[[float], None] = time.sleep) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stack", help="Start db and backend with eval/ mounted.")
    commands.add_parser("prompts", help="Save the SQL prompts the micro-benchmark sends.")
    run = commands.add_parser("run", help="Benchmark candidates on one server.")
    run.add_argument("--server", choices=SERVER_KINDS, required=True)
    run.add_argument("--candidates", nargs="*", default=[c.key for c in CANDIDATES])
    run.add_argument("--runs", type=int, default=3)
    run.add_argument("--structured-output", choices=STRUCTURED_OUTPUTS, default="prompt")
    run.add_argument("--cooldown", type=float, default=60.0, help="Seconds between runs.")
    run.add_argument("--allow-battery", action="store_true", help="Run without mains power.")
    run.add_argument("--out", type=Path, default=OUT_DIR, help="Results folder (for trial runs).")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if args.command == "stack":
        subprocess.run(compose("up", "-d", "--wait", "db", "backend"), check=True)  # noqa: S603
        return 0
    if args.command == "prompts":
        logger.info("saved %s", dump_prompts())
        return 0

    if environment.on_battery() and not args.allow_battery:
        raise SystemExit("on battery: plug the Mac in (or pass --allow-battery for a dry run)")
    if not PROMPTS.exists():
        raise SystemExit(f"{PROMPTS} is missing: run `python -m bench.runner prompts` first")
    prompts = micro.load_prompts(PROMPTS)
    plans = plan_runs(
        [get(key) for key in args.candidates], args.server, args.structured_output, args.runs
    )
    record_context(args.out, plans=plans)
    for index, plan in enumerate(plans):
        if index:
            sleep(args.cooldown)
        logger.info("[%d/%d] %s", index + 1, len(plans), plan.name)
        bench_once(plan, prompts, out=args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
