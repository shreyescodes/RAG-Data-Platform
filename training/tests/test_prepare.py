from __future__ import annotations

import importlib.metadata
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from bench import candidates, prepare
from bench.candidates import CANDIDATES, Candidate

CANDIDATE = CANDIDATES[0]


@pytest.fixture(autouse=True)
def _fixed_mlx_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib.metadata, "version", lambda _: "9.9.9")


def test_every_candidate_is_pinned_to_a_full_revision() -> None:
    for candidate in CANDIDATES:
        assert len(candidate.revision) == 40
        int(candidate.revision, 16)


def test_candidate_keys_are_unique_and_lookups_fail_loudly() -> None:
    assert len({c.key for c in CANDIDATES}) == len(CANDIDATES)
    assert candidates.get(CANDIDATE.key) is CANDIDATE
    with pytest.raises(KeyError, match="known"):
        candidates.get("no-such-model")


def test_convert_command_quantises_the_same_way_for_every_model() -> None:
    command = prepare.convert_command(Path("/src"), Path("/dest"))
    assert command[1:4] == ["-m", "mlx_lm", "convert"]
    assert command[command.index("--hf-path") + 1] == "/src"
    assert command[command.index("--mlx-path") + 1] == "/dest"
    assert command[command.index("--q-bits") + 1] == "4"
    assert command[command.index("--q-group-size") + 1] == "64"
    assert "--quantize" in command


def _fake_convert(calls: list[list[str]]) -> Any:
    def run(command: list[str], check: bool) -> None:
        assert check
        calls.append(command)
        dest = Path(command[command.index("--mlx-path") + 1])
        dest.mkdir(parents=True)

    return run


def test_prepare_converts_and_records_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(prepare, "download", lambda _: tmp_path / "snapshot")
    monkeypatch.setattr(subprocess, "run", _fake_convert(calls))

    dest = prepare.prepare(CANDIDATE, models_dir=tmp_path)

    assert len(calls) == 1
    record = json.loads((dest / prepare.PROVENANCE).read_text())
    assert record["revision"] == CANDIDATE.revision
    assert record["mlx_lm"] == "9.9.9"
    assert str(tmp_path) not in json.dumps(record["command"])


def test_prepare_skips_a_current_conversion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = CANDIDATE.mlx_dir(tmp_path)
    dest.mkdir()
    (dest / prepare.PROVENANCE).write_text(json.dumps(prepare.provenance(CANDIDATE)))
    monkeypatch.setattr(prepare, "download", lambda _: pytest.fail("should not download"))

    assert prepare.prepare(CANDIDATE, models_dir=tmp_path) == dest


@pytest.mark.parametrize("recorded", [None, "not json", {"revision": "0" * 40}])
def test_prepare_refuses_to_overwrite_a_different_conversion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded: object
) -> None:
    dest = CANDIDATE.mlx_dir(tmp_path)
    dest.mkdir()
    if recorded is not None:
        text = recorded if isinstance(recorded, str) else json.dumps(recorded)
        (dest / prepare.PROVENANCE).write_text(text)
    monkeypatch.setattr(prepare, "download", lambda _: pytest.fail("should not download"))

    with pytest.raises(SystemExit, match="does not match"):
        prepare.prepare(CANDIDATE, models_dir=tmp_path)


def test_main_runs_only_the_named_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Candidate] = []

    def fake_prepare(candidate: Candidate) -> Path:
        seen.append(candidate)
        return Path()

    monkeypatch.setattr(prepare, "prepare", fake_prepare)

    assert prepare.main([CANDIDATES[1].key]) == 0
    assert seen == [CANDIDATES[1]]
