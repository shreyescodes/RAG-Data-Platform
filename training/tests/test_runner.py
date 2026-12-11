from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bench import environment, runner
from bench.candidates import get
from bench.micro import Prompt, Sample
from bench.runner import RunPlan
from bench.server import ServerSpec

QWEN = get("qwen3.5-2b")


class FakeRunner:
    """Stands in for subprocess.run: records commands and fakes `docker compose cp`."""

    def __init__(self, files: dict[str, str] | None = None) -> None:
        self.commands: list[list[str]] = []
        self.files = files or {}

    def __call__(self, command: list[str], check: bool) -> None:
        self.commands.append(command)
        if "cp" in command:
            source, dest = command[-2], Path(command[-1])
            name = source.rsplit("/", 1)[-1]
            dest.write_text(self.files.get(name, "{}"))


class FakeServer:
    def __init__(self, spec: ServerSpec, log_path: Path) -> None:
        self.spec = spec
        self.log_path = log_path
        self.stopped = False

    def __enter__(self) -> FakeServer:
        return self

    def __exit__(self, *_: object) -> None:
        self.stopped = True

    def wait_ready(self) -> float:
        return 1.234

    def peak_memory_bytes(self) -> int:
        return 2_000_000_000


def test_compose_uses_the_bench_override_and_exec_passes_env() -> None:
    command = runner.exec_in_backend({"A": "1", "B": ""}, ["python", "-V"])
    assert command[:2] == ["docker", "compose"]
    assert command.count("-f") == 2
    assert command[-1].endswith("-V")
    assert command[command.index("exec") :] == [
        "exec", "-T", "-e", "A=1", "-e", "B=", "backend", "python", "-V",
    ]  # fmt: skip


def test_model_env_blanks_the_hosted_key_and_fallback() -> None:
    env = runner.model_env("http://h:1/v1", "m", "prompt")
    assert env["LLM_API_KEY"] == ""
    assert env["LLM_FALLBACK_MODEL"] == ""
    assert env["LLM_STRUCTURED_OUTPUT"] == "prompt"


def test_eval_argv_scores_sql_only_without_pauses() -> None:
    argv = runner.eval_argv("x", only=["a", "b"], prompts_out="/tmp/p.jsonl")
    assert argv[:4] == ["python", "-m", "eval.run", "--sql-only"]
    assert argv[argv.index("--pause") + 1] == "0"
    assert argv[argv.index("--out") + 1] == "/tmp/bench/x.md"
    assert argv[argv.index("--only") + 1 : argv.index("--only") + 3] == ["a", "b"]
    assert argv[-1] == "/tmp/p.jsonl"


def test_accuracy_ids_are_the_fifty_scored_cases() -> None:
    ids = runner.accuracy_ids()
    assert len(ids) == 50
    assert len(set(ids)) == 50


def _prompt_lines(count: int) -> str:
    return "".join(
        json.dumps({"id": f"c{i}", "system": "s", "user": "u"}) + "\n" for i in range(count)
    )


def test_dump_prompts_runs_the_stub_with_caches_off(tmp_path: Path) -> None:
    fake = FakeRunner({"prompts.jsonl": _prompt_lines(50)})

    dest = runner.dump_prompts(fake, dest=tmp_path / "prompts.jsonl")

    exec_command = fake.commands[0]
    assert "LLM_CACHE_ENABLED=false" in exec_command
    assert "SEMANTIC_CACHE_ENABLED=false" in exec_command
    assert "eval.stub_llm" in exec_command[-1]
    assert "--prompts-out" in exec_command[-1]
    assert len(dest.read_text().splitlines()) == 50


def test_dump_prompts_fails_when_a_prompt_is_missing(tmp_path: Path) -> None:
    fake = FakeRunner({"prompts.jsonl": _prompt_lines(49)})
    with pytest.raises(SystemExit, match="saved 49 prompts, expected 50"):
        runner.dump_prompts(fake, dest=tmp_path / "prompts.jsonl")


def test_plan_names_and_folders_are_unique_per_run() -> None:
    plans = runner.plan_runs([QWEN], "mlx_lm", "prompt", runs=3)
    assert [p.number for p in plans] == [1, 2, 3]
    assert len({p.name for p in plans}) == 3
    assert plans[0].directory(Path("/o")) == Path("/o/mlx_lm/qwen3.5-2b/prompt/run-1")


def test_llama_runs_serve_the_q4_k_m_gguf(tmp_path: Path) -> None:
    spec = runner.server_spec(RunPlan(QWEN, "llama_cpp", "prompt", 1), models_dir=tmp_path)
    assert spec.command[spec.command.index("--model") + 1] == str(
        tmp_path / "qwen3.5-2b-Q4_K_M.gguf"
    )


def _fake_samples(*_: Any, **__: Any) -> list[Sample]:
    return [Sample("c0", 0.2, 1.2, 100, 0, 21, 0, "{}")]


def test_bench_once_evaluates_benchmarks_and_records_the_server(tmp_path: Path) -> None:
    plan = RunPlan(QWEN, "mlx_lm", "prompt", 1)
    fake = FakeRunner({f"{plan.name}.json": json.dumps({"results": []})})

    run_dir = runner.bench_once(
        plan,
        [Prompt("c0", "s", "u")],
        out=tmp_path,
        models_dir=tmp_path,
        runner=fake,
        server_factory=FakeServer,
        micro_run=_fake_samples,
    )

    eval_command = fake.commands[0]
    assert "LLM_BASE_URL=http://host.docker.internal:8091/v1" in eval_command
    assert f"LLM_MODEL={QWEN.mlx_dir(tmp_path).name}" in eval_command
    assert json.loads((run_dir / "eval.json").read_text()) == {"results": []}
    micro_out = json.loads((run_dir / "micro.json").read_text())
    assert micro_out["summary"]["requests"] == 1
    server = json.loads((run_dir / "server.json").read_text())
    assert server["peak_memory_bytes"] == 2_000_000_000
    assert server["ready_s"] == 1.23
    assert server["command"][0] == Path(server["command"][0]).name  # no local paths


def test_json_schema_runs_skip_the_micro_benchmark(tmp_path: Path) -> None:
    plan = RunPlan(QWEN, "llama_cpp", "json_schema", 1)

    def no_micro(*_: Any, **__: Any) -> list[Sample]:
        raise AssertionError("micro-benchmark should not run")

    run_dir = runner.bench_once(
        plan,
        [],
        out=tmp_path,
        models_dir=tmp_path,
        runner=FakeRunner(),
        server_factory=FakeServer,
        micro_run=no_micro,
    )
    assert json.loads((run_dir / "micro.json").read_text())["samples"] == []


def test_run_refuses_to_benchmark_on_battery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(environment, "on_battery", lambda: True)
    with pytest.raises(SystemExit, match="on battery"):
        runner.main(["run", "--server", "mlx_lm"])


def test_run_needs_the_saved_prompts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(environment, "on_battery", lambda: False)
    monkeypatch.setattr(runner, "PROMPTS", tmp_path / "missing.jsonl")
    with pytest.raises(SystemExit, match=r"bench\.runner prompts"):
        runner.main(["run", "--server", "mlx_lm"])


def test_run_writes_to_the_folder_given(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    prompts = tmp_path / "prompts.jsonl"
    prompts.write_text(json.dumps({"id": "c0", "system": "s", "user": "u"}) + "\n")
    seen: list[Path] = []
    monkeypatch.setattr(environment, "on_battery", lambda: False)
    monkeypatch.setattr(runner, "PROMPTS", prompts)
    monkeypatch.setattr(runner, "record_context", lambda out, plans: seen.append(out))
    monkeypatch.setattr(runner, "bench_once", lambda plan, p, out: seen.append(out))

    args = ["run", "--server", "mlx_lm", "--candidates", "qwen3.5-2b", "--runs", "2"]
    assert runner.main([*args, "--out", str(tmp_path / "trial")], sleep=lambda _: None) == 0
    assert seen == [tmp_path / "trial"] * 3
