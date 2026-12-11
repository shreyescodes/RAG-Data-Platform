from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bench import aggregate
from bench.aggregate import Row
from bench.checks import CHECKS


def _case(passed: bool, sql_ms: float | None, valid: bool | None, kind: str = "accuracy") -> Any:
    return {"kind": kind, "passed": passed, "sql_ms": sql_ms, "json_first_try": valid}


def _write_run(
    folder: Path, passed: int, sql_ms: list[float], ttft: float, peak: int | None = None
) -> None:
    folder.mkdir(parents=True)
    accuracy = [_case(i < passed, ms, True) for i, ms in enumerate(sql_ms)]
    behaviour = [_case(True, None, None, kind="guardrail") for _ in range(2)]
    accuracy[0]["json_first_try"] = False
    (folder / "eval.json").write_text(json.dumps({"results": accuracy + behaviour}))
    summary = {"ttft_ms_p50": ttft, "prompt_tps_p50": 900.0, "decode_tps_p50": 40.0}
    (folder / "micro.json").write_text(json.dumps({"summary": {**summary, "reasoning_chars": 0}}))
    (folder / "server.json").write_text(json.dumps({"peak_memory_bytes": peak}))


def test_percentile_is_nearest_rank() -> None:
    values = [float(v) for v in range(1, 21)]
    assert aggregate.percentile(values, 50) == 10.0
    assert aggregate.percentile(values, 95) == 19.0
    assert aggregate.percentile([], 95) is None


def test_runs_are_combined_with_medians(tmp_path: Path) -> None:
    base = tmp_path / "mlx_lm" / "qwen3.5-2b" / "prompt"
    _write_run(base / "run-1", passed=3, sql_ms=[100, 200, 300, 400], ttft=50, peak=2_000_000_000)
    _write_run(base / "run-2", passed=4, sql_ms=[100, 200, 300, 900], ttft=70, peak=3_000_000_000)
    _write_run(base / "run-3", passed=2, sql_ms=[100, 200, 300, 500], ttft=60, peak=2_500_000_000)
    (base / "run-4").mkdir()  # an unfinished run is ignored

    [row] = aggregate.collect(tmp_path)

    assert row.runs == 3
    assert (row.accuracy, row.accuracy_of) == (3, 4)
    assert (row.behaviour, row.behaviour_of) == (2, 2)
    assert row.json_valid_rate == pytest.approx(3 / 4)
    assert row.sql_p95_ms == 500  # medians of 400, 900 and 500
    assert row.ttft_p50_ms == 60
    assert row.peak_memory_gb == pytest.approx(2.5)


def _row(key: str, accuracy: float, p95: float | None, **kwargs: Any) -> Row:
    values: dict[str, Any] = {
        "candidate": key, "label": key, "server": "mlx_lm", "structured_output": "prompt",
        "runs": 3, "accuracy": accuracy, "accuracy_of": 50, "behaviour": 6, "behaviour_of": 6,
        "json_valid_rate": 1.0, "sql_p50_ms": 500.0, "sql_p95_ms": p95, "ttft_p50_ms": 100.0,
        "prompt_tps": 900.0, "decode_tps": 40.0, "peak_memory_gb": 2.0, "reasoning_chars": 0,
    }  # fmt: skip
    values.update(kwargs)
    return Row(**values)


PICKABLE = {key: {"pickable": True} for key in ("a", "b", "c")}


def test_pick_takes_the_most_accurate_within_the_latency_limit() -> None:
    rows = [_row("a", 40, 900), _row("b", 46, 1_400), _row("c", 48, 1_600)]
    chosen = aggregate.pick(rows, PICKABLE, "mlx_lm")
    assert chosen["candidate"] == "b"  # c is more accurate but too slow
    assert "46/50" in chosen["reason"]


def test_pick_breaks_ties_on_the_lower_p95() -> None:
    rows = [_row("a", 45, 1_200), _row("b", 45, 800)]
    assert aggregate.pick(rows, PICKABLE, "mlx_lm")["candidate"] == "b"


def test_pick_skips_models_that_failed_a_check_or_another_server() -> None:
    rows = [_row("a", 49, 500), _row("b", 30, 500), _row("c", 50, 500, server="llama_cpp")]
    checks = {"a": {"pickable": False}, "b": {"pickable": True}, "c": {"pickable": True}}
    assert aggregate.pick(rows, checks, "mlx_lm")["candidate"] == "b"


def test_pick_reports_when_nothing_qualifies() -> None:
    chosen = aggregate.pick([_row("a", 49, 2_000), _row("b", 49, None)], PICKABLE, "mlx_lm")
    assert chosen["candidate"] is None


def test_reference_reads_the_hosted_run(tmp_path: Path) -> None:
    path = tmp_path / "evaluation.json"
    results = [_case(True, None, None)] * 3 + [_case(False, None, None)]
    results += [_case(True, None, None, kind="guardrail")]
    path.write_text(json.dumps({"meta": {"model": "big", "date": "d"}, "results": results}))
    ref = aggregate.reference(path)
    assert ref is not None
    assert (ref["accuracy"], ref["accuracy_of"], ref["behaviour"]) == (3, 4, 1)
    assert aggregate.reference(tmp_path / "missing.json") is None


def test_report_has_every_section_and_no_raw_none() -> None:
    rows = [
        _row("qwen3.5-2b", 44, 1_100),
        _row("qwen3.5-2b", 45, 900, server="llama_cpp", structured_output="json_schema"),
        _row("qwen3.5-4b", 47, None, ttft_p50_ms=None),
    ]
    checks = {
        "qwen3.5-2b": {"pickable": True, "checks": [{"name": n, "passed": True} for n in CHECKS]}
    }
    chosen = aggregate.pick(rows, checks, "mlx_lm")
    ref = {"model": "openai/gpt-oss-120b", "date": "2026-11-19", "accuracy": 49,
           "accuracy_of": 50, "behaviour": 6, "behaviour_of": 6}  # fmt: skip
    context = {"machine": {"model": "MacBook Air"}, "tools": {"mlx_lm": "0.32.2"}, "commit": {}}

    report = aggregate.render(rows, checks, chosen, ref, context, "mlx_lm")

    assert "**Picked: Qwen3.5-2B**" in report
    assert "## Other servers and modes" in report
    assert "`json_schema`" in report
    assert "49/50" in report
    assert "not measured" in report  # a missing figure is said, not printed as None
    assert "None" not in report
    assert "—" not in report  # docs style: no em dashes
    assert "not run" in report  # a model whose checks have not run
