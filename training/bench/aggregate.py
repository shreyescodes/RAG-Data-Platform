"""Turn benchmark runs into docs/evaluation-local-llm.md and .json, and pick the base model.

Every figure comes from files the runner and checks wrote under `bench/out/`;
the hosted reference row comes from `docs/evaluation.json` (`eval.run`).
Per-run figures are combined with the median across runs.

Pick rule (BRIEF.md, Phase 0): the most accurate candidate whose SQL-generation
p95 is 1.5 s or less, among candidates that passed every check. Ties go to the
lower p95.

Usage, from `training/`:

    uv run python -m bench.aggregate --server mlx_lm
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from bench.candidates import CANDIDATES, Candidate
from bench.checks import CHECKS
from bench.checks import OUT_DIR as CHECKS_DIR
from bench.runner import OUT_DIR
from bench.server import SERVER_KINDS

REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs"
REFERENCE = DOCS / "evaluation.json"
P95_LIMIT_MS = 1_500.0
SERVER_LABELS = {"mlx_lm": "mlx_lm.server", "llama_cpp": "llama.cpp llama-server"}


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest rank, as in backend/app/observability/aggregation.py."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(q / 100 * len(ordered))) - 1]


def _median(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return statistics.median(present) if present else None


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run_stats(run_dir: Path) -> dict[str, Any]:
    results = _read(run_dir / "eval.json").get("results", [])
    accuracy = [r for r in results if r.get("kind", "accuracy") == "accuracy"]
    behaviour = [r for r in results if r.get("kind", "accuracy") != "accuracy"]
    scored = [r["json_first_try"] for r in results if r.get("json_first_try") is not None]
    sql_ms = [r["sql_ms"] for r in accuracy if r.get("sql_ms") is not None]
    micro_file, server_file = run_dir / "micro.json", run_dir / "server.json"
    micro = _read(micro_file)["summary"] if micro_file.exists() else {}
    server = _read(server_file) if server_file.exists() else {}
    return {
        "accuracy": sum(bool(r["passed"]) for r in accuracy),
        "accuracy_of": len(accuracy),
        "behaviour": sum(bool(r["passed"]) for r in behaviour),
        "behaviour_of": len(behaviour),
        "json_valid": sum(scored),
        "json_scored": len(scored),
        "sql_p50_ms": percentile(sql_ms, 50),
        "sql_p95_ms": percentile(sql_ms, 95),
        "ttft_p50_ms": micro.get("ttft_ms_p50"),
        "prompt_tps": micro.get("prompt_tps_p50"),
        "decode_tps": micro.get("decode_tps_p50"),
        "reasoning_chars": micro.get("reasoning_chars"),
        "peak_memory_gb": (server["peak_memory_bytes"] / 1e9)
        if server.get("peak_memory_bytes")
        else None,
    }


@dataclass
class Row:
    candidate: str
    label: str
    server: str
    structured_output: str
    runs: int
    accuracy: float | None
    accuracy_of: int
    behaviour: float | None
    behaviour_of: int
    json_valid_rate: float | None
    sql_p50_ms: float | None
    sql_p95_ms: float | None
    ttft_p50_ms: float | None
    prompt_tps: float | None
    decode_tps: float | None
    peak_memory_gb: float | None
    reasoning_chars: float | None


def combine(candidate: Candidate, server: str, mode: str, runs: list[dict[str, Any]]) -> Row:
    def med(key: str) -> float | None:
        return _median([r[key] for r in runs])

    rates = [r["json_valid"] / r["json_scored"] for r in runs if r["json_scored"]]
    return Row(
        candidate=candidate.key,
        label=candidate.label,
        server=server,
        structured_output=mode,
        runs=len(runs),
        accuracy=med("accuracy"),
        accuracy_of=max((r["accuracy_of"] for r in runs), default=0),
        behaviour=med("behaviour"),
        behaviour_of=max((r["behaviour_of"] for r in runs), default=0),
        json_valid_rate=_median(rates),
        sql_p50_ms=med("sql_p50_ms"),
        sql_p95_ms=med("sql_p95_ms"),
        ttft_p50_ms=med("ttft_p50_ms"),
        prompt_tps=med("prompt_tps"),
        decode_tps=med("decode_tps"),
        peak_memory_gb=med("peak_memory_gb"),
        reasoning_chars=med("reasoning_chars"),
    )


def collect(out: Path = OUT_DIR) -> list[Row]:
    rows = []
    for server in SERVER_KINDS:
        for candidate in CANDIDATES:
            for mode in ("prompt", "json_schema"):
                folder = out / server / candidate.key / mode
                done = [d for d in sorted(folder.glob("run-*")) if (d / "eval.json").exists()]
                runs = [run_stats(d) for d in done]
                if runs:
                    rows.append(combine(candidate, server, mode, runs))
    return rows


def load_checks(directory: Path = CHECKS_DIR) -> dict[str, dict[str, Any]]:
    return {path.stem: _read(path) for path in sorted(directory.glob("*.json"))}


def pick(rows: Sequence[Row], checks: dict[str, dict[str, Any]], server: str) -> dict[str, Any]:
    eligible = [
        r
        for r in rows
        if r.server == server
        and r.structured_output == "prompt"
        and checks.get(r.candidate, {}).get("pickable")
        and r.sql_p95_ms is not None
        and r.sql_p95_ms <= P95_LIMIT_MS
        and r.accuracy is not None
    ]
    if not eligible:
        return {"candidate": None, "reason": "no candidate passed every check with p95 <= 1.5 s"}
    best = max(eligible, key=lambda r: (r.accuracy or 0.0, -(r.sql_p95_ms or 0.0)))
    return {
        "candidate": best.candidate,
        "reason": f"most accurate ({best.accuracy:g}/{best.accuracy_of}) of "
        f"{len(eligible)} eligible, SQL p95 {best.sql_p95_ms:,.0f} ms",
    }


def reference(path: Path = REFERENCE) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data = _read(path)
    results = data.get("results", [])
    accuracy = [r for r in results if r.get("kind", "accuracy") == "accuracy"]
    behaviour = [r for r in results if r.get("kind", "accuracy") != "accuracy"]
    meta = data.get("meta", {})
    return {
        "model": meta.get("model"),
        "date": meta.get("date"),
        "accuracy": sum(bool(r["passed"]) for r in accuracy),
        "accuracy_of": len(accuracy),
        "behaviour": sum(bool(r["passed"]) for r in behaviour),
        "behaviour_of": len(behaviour),
        "source": "docs/evaluation.json",
    }


def _num(value: float | None, digits: int = 0, unit: str = "") -> str:
    if value is None:
        return "not measured"
    return f"{value:,.{digits}f}{unit}"


def _score(value: float | None, of: int) -> str:
    return "not measured" if value is None else f"{value:g}/{of}"


def _text(value: Any) -> str:
    return "unknown" if value in (None, "") else str(value)


def _mark(passed: bool | None) -> str:
    if passed is None:
        return "not run"
    return "pass" if passed else "**fail**"


def _rate(value: float | None) -> str:
    return "not measured" if value is None else f"{value * 100:.0f}%"


def render(
    rows: Sequence[Row],
    checks: dict[str, dict[str, Any]],
    chosen: dict[str, Any],
    ref: dict[str, Any] | None,
    context: dict[str, Any],
    server: str,
) -> str:
    machine = context.get("machine", {})
    tools = context.get("tools", {})
    commit = context.get("commit", {})
    main = [r for r in rows if r.server == server and r.structured_output == "prompt"]
    lines = [
        "# Local LLM evaluation",
        "",
        "[← Back to the README](../README.md)",
        "",
        "Three small open models on one MacBook Air, against the same 50 SQL questions and",
        "6 behaviour checks as the hosted model. Generated by `python -m bench.aggregate`",
        "(in `training/`) from runs of `python -m bench.runner`. Do not edit by hand.",
        "",
        f"- **Machine:** {_text(machine.get('model'))}, {_text(machine.get('chip'))}, "
        f"{_text(machine.get('cpu_cores'))} CPU cores, {_text(machine.get('gpu_cores'))} GPU "
        f"cores, {_text(machine.get('memory'))}, {_text(machine.get('os'))}",
        f"- **Tools:** mlx {_text(tools.get('mlx'))}, mlx-lm {_text(tools.get('mlx_lm'))}, "
        f"llama.cpp {_text(tools.get('llama_cpp'))}",
        f"- **Commit:** `{_text(str(commit.get('sha') or '')[:12] or None)}`"
        + (" (uncommitted changes)" if commit.get("dirty") else ""),
        f"- **Benchmarked:** {_text(context.get('date'))} · **Report:** "
        f"{dt.datetime.now(dt.UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        f"## Results on {SERVER_LABELS.get(server, server)} (`LLM_STRUCTURED_OUTPUT=prompt`)",
        "",
        "Median of the runs shown. SQL latency is the pipeline's `sql_generation` stage,",
        "retries included. Time to first token and tokens per second come from streaming",
        "the same 50 SQL prompts straight at the server.",
        "",
        "| Model | Runs | SQL accuracy | Behaviour checks | First-try JSON | SQL p50 | SQL p95 "
        "| First token p50 | Prompt tok/s | Decode tok/s | Peak memory |",
        "|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    for r in main:
        lines.append(
            f"| {r.label} | {r.runs} | {_score(r.accuracy, r.accuracy_of)} "
            f"| {_score(r.behaviour, r.behaviour_of)} | {_rate(r.json_valid_rate)} "
            f"| {_num(r.sql_p50_ms, unit=' ms')} | {_num(r.sql_p95_ms, unit=' ms')} "
            f"| {_num(r.ttft_p50_ms, unit=' ms')} | {_num(r.prompt_tps)} | {_num(r.decode_tps)} "
            f"| {_num(r.peak_memory_gb, 2, ' GB')} |"
        )
    if ref:
        lines.append(
            f"| `{ref['model']}` (hosted reference, {ref['date']}) | 1 "
            f"| {_score(ref['accuracy'], ref['accuracy_of'])} "
            f"| {_score(ref['behaviour'], ref['behaviour_of'])} | not recorded | not comparable "
            "| not comparable | not comparable | not comparable | not comparable | hosted |"
        )
    lines += ["", "## Pick", ""]
    lines.append(
        "Rule: the most accurate model whose SQL-generation p95 is 1.5 s or less, among models "
        "that passed every check below."
    )
    lines.append("")
    if chosen["candidate"]:
        label = next(c.label for c in CANDIDATES if c.key == chosen["candidate"])
        lines.append(f"**Picked: {label}**, {chosen['reason']}.")
    else:
        lines.append(f"**No model meets the rule:** {chosen['reason']}.")

    others = [r for r in rows if r not in main]
    if others:
        lines += [
            "",
            "## Other servers and modes",
            "",
            "| Model | Server | Structured output | Runs | SQL accuracy | First-try JSON "
            "| SQL p95 | First token p50 | Decode tok/s | Peak memory |",
            "|---|---|---|--:|--:|--:|--:|--:|--:|--:|",
        ]
        for r in others:
            lines.append(
                f"| {r.label} | {SERVER_LABELS.get(r.server, r.server)} | `{r.structured_output}` "
                f"| {r.runs} | {_score(r.accuracy, r.accuracy_of)} | {_rate(r.json_valid_rate)} "
                f"| {_num(r.sql_p95_ms, unit=' ms')} | {_num(r.ttft_p50_ms, unit=' ms')} "
                f"| {_num(r.decode_tps)} | {_num(r.peak_memory_gb, 2, ' GB')} |"
            )

    lines += [
        "",
        "## Checks",
        "",
        "A model that fails a check can be benchmarked but not picked (`python -m bench.checks`).",
        "",
        "| Model | " + " | ".join(f"`{name}`" for name in CHECKS) + " |",
        "|---|" + "|".join(":-:" for _ in CHECKS) + "|",
    ]
    for candidate in CANDIDATES:
        found = {c["name"]: c["passed"] for c in checks.get(candidate.key, {}).get("checks", [])}
        marks = [_mark(found.get(name)) for name in CHECKS]
        lines.append(f"| {candidate.label} | " + " | ".join(marks) + " |")

    lines += ["", "## Models", "", "| Model | Source | Revision | Quantisation | Licence |"]
    lines.append("|---|---|---|---|---|")
    for candidate in CANDIDATES:
        lines.append(
            f"| {candidate.label} | `{candidate.hf_repo}` | `{candidate.revision[:12]}` "
            f"| MLX {candidate.quantisation}; GGUF Q4_K_M | {candidate.licence} |"
        )
    lines += [
        "",
        "Each model was converted from the original weights at that revision by",
        "`python -m bench.prepare` (MLX) and `python -m bench.gguf` (GGUF). Qwen3.5's",
        "thinking mode is switched off with the chat-template argument",
        '`{"enable_thinking": false}`; the micro-benchmark counts any reasoning text the',
        "server returns, and it must be zero.",
    ]
    return "\n".join(lines) + "\n"


def latest_context(out: Path = OUT_DIR) -> dict[str, Any]:
    files = sorted(out.glob("context-*.json"))
    return _read(files[-1]) if files else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--server", choices=SERVER_KINDS, required=True)
    parser.add_argument("--out", type=Path, default=DOCS / "evaluation-local-llm.md")
    parser.add_argument("--runs-dir", type=Path, default=OUT_DIR, help="The runner's results.")
    args = parser.parse_args(argv)

    rows = collect(args.runs_dir)
    checks = load_checks()
    chosen = pick(rows, checks, args.server)
    ref = reference()
    context = latest_context(args.runs_dir)
    args.out.write_text(render(rows, checks, chosen, ref, context, args.server), encoding="utf-8")
    payload = {
        "server": args.server,
        "context": context,
        "rows": [asdict(r) for r in rows],
        "checks": checks,
        "pick": chosen,
        "reference": ref,
    }
    args.out.with_suffix(".json").write_text(
        json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
