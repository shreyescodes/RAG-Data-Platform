from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from bench import checks, gguf
from bench.candidates import get

CODER = get("qwen2.5-coder-1.5b")
QWEN = get("qwen3.5-2b")
EVAL_CASES = Path(__file__).resolve().parents[2] / "backend" / "eval" / "cases.json"

Reply = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _done(stdout: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, "")


def _load_reply(output: str = "OK", vision: int = 0) -> str:
    result = {"parameters": 300, "vision_parameters": vision, "prompt_tail": "x", "output": output}
    return "loading...\nRESULT " + json.dumps(result) + "\n"


# What the trainers print (mlx-lm 0.32 and mlx-lm-lora 5.10).
SAMPLE_SFT_LOG = (
    "Training\n     4    2.310 ▼    1,204    0.9k\n     5    2.100 ▼    1,250    1.2k\n"
)
SAMPLE_DPO_LOG = (
    "Iter 3: loss 0.693, acc 0.500, margin 0.001, it/s 1.2, tok/s 300.5, peak_mem 2.104GB"
)


class FakeRunner:
    """Answers each command by what it runs; training commands also save an adapter."""

    def __init__(self, fail: str | None = None, load: str | None = None) -> None:
        self.fail = fail
        self.load = load or _load_reply()
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        text = " ".join(command)
        if self.fail and self.fail in text:
            return _done("it broke", code=1)
        if "-c" in command:
            return _done(self.load)
        if "--adapter-path" in command and "--train" in command:
            adapter = Path(command[command.index("--adapter-path") + 1])
            adapter.mkdir(parents=True, exist_ok=True)
            (adapter / "adapters.safetensors").write_bytes(b"x")
            if "mlx_lm_lora.train" in command:
                return _done(SAMPLE_DPO_LOG)
            return _done(SAMPLE_SFT_LOG)
        if "fuse" in command:
            fused = Path(command[command.index("--save-path") + 1])
            fused.mkdir(parents=True)
            (fused / "tokenizer_config.json").write_text('{"extra_special_tokens": []}')
        if command[0] == "llama-quantize":
            Path(command[2]).write_bytes(b"\0" * 1000)
        return _done()


@pytest.fixture
def original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The downloaded original weights, with tokenizer files written by transformers 4."""
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "tokenizer_config.json").write_text('{"model_max_length": 32768}')
    (snapshot / "tokenizer.json").write_text("{}")
    monkeypatch.setattr(checks, "local_snapshot", lambda _: snapshot)
    return snapshot


@pytest.fixture
def models(tmp_path: Path, original: Path) -> Path:
    for candidate in (CODER, QWEN):
        candidate.mlx_dir(tmp_path).mkdir()
    (gguf.source_dir(tmp_path)).mkdir()
    (gguf.source_dir(tmp_path) / "convert_hf_to_gguf.py").write_text("")
    return tmp_path


def test_all_checks_pass_for_a_healthy_candidate(models: Path) -> None:
    results = checks.check_candidate(QWEN, models, FakeRunner())

    assert [r.name for r in results] == list(checks.CHECKS)
    assert all(r.passed for r in results), [(r.name, r.detail) for r in results]
    metrics = {r.name: r.metrics for r in results}
    assert metrics["sft_mlx_lm"] == {"tokens_per_s": 1250.0}
    assert metrics["dpo_mlx_lm_lora"] == {"tokens_per_s": 300.5, "peak_mem_gb": 2.104}
    export = next(r for r in results if r.name == "gguf")
    assert "tokenizer_config.json" in export.detail


def test_the_load_check_turns_thinking_off_only_for_qwen35(models: Path) -> None:
    fake = FakeRunner()
    checks.check_candidate(QWEN, models, fake)
    checks.check_candidate(CODER, models, fake)
    loads = [c for c in fake.commands if "-c" in c]
    assert [c[-1] for c in loads] == ["1", "0"]


@pytest.mark.parametrize(
    ("load", "failing"),
    [
        (_load_reply(vision=12), {"text_only"}),
        (_load_reply(output=""), {"text_only"}),
        (_load_reply(output="<think>hmm</think>OK"), {"thinking_off"}),
        ("Traceback: unknown model type", {"text_only", "thinking_off"}),
    ],
)
def test_load_check_failures(models: Path, load: str, failing: set[str]) -> None:
    results = checks.check_candidate(QWEN, models, FakeRunner(load=load))
    assert {r.name for r in results if not r.passed} == failing


@pytest.mark.parametrize(
    ("fail", "failing"),
    [
        ("mlx_lm lora", {"sft_mlx_lm", "gguf"}),  # no adapter, so nothing to export
        ("mlx_lm_lora.train", {"dpo_mlx_lm_lora"}),
        ("convert_hf_to_gguf.py", {"gguf"}),
        ("llama-completion", {"gguf"}),
    ],
)
def test_a_failing_step_fails_only_its_checks(models: Path, fail: str, failing: set[str]) -> None:
    results = checks.check_candidate(QWEN, models, FakeRunner(fail=fail))
    assert {r.name for r in results if not r.passed} == failing


def test_the_export_follows_the_phase_4_path(models: Path) -> None:
    fake = FakeRunner()
    checks.check_candidate(QWEN, models, fake)
    export = [c for c in fake.commands if "fuse" in c or c[0] in {"uv", "llama-quantize"}]
    assert "--dequantize" in export[0]
    assert "convert_hf_to_gguf.py" in export[1][export[1].index("python") + 1]
    assert export[2][-1] == "Q4_K_M"


def test_the_export_uses_the_original_tokenizer_files(models: Path) -> None:
    converted: list[str] = []

    class Watching(FakeRunner):
        def __call__(self, command: list[str]) -> subprocess.CompletedProcess[str]:
            if "convert_hf_to_gguf.py" in " ".join(command):
                fused = Path(command[command.index("--outfile") - 1])
                converted.append((fused / "tokenizer_config.json").read_text())
            return super().__call__(command)

    checks.check_candidate(QWEN, models, Watching())
    assert converted == ['{"model_max_length": 32768}']


def test_the_export_needs_the_original_weights(
    models: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checks, "local_snapshot", lambda _: None)
    results = checks.check_candidate(QWEN, models, FakeRunner())
    export = next(r for r in results if r.name == "gguf")
    assert not export.passed
    assert "bench.prepare" in export.detail


def test_restore_tokenizer_copies_only_files_the_original_has(tmp_path: Path) -> None:
    original, fused = tmp_path / "o", tmp_path / "f"
    original.mkdir()
    fused.mkdir()
    (original / "vocab.json").write_text("v")
    (original / "model.safetensors").write_text("weights")
    assert gguf.restore_tokenizer(original, fused) == ["vocab.json"]
    assert not (fused / "model.safetensors").exists()


def test_the_export_clones_llama_cpp_when_missing(tmp_path: Path, original: Path) -> None:
    QWEN.mlx_dir(tmp_path).mkdir()
    fake = FakeRunner()
    checks.check_candidate(QWEN, tmp_path, fake)
    clone = next(c for c in fake.commands if c[:2] == ["git", "clone"])
    assert clone[clone.index("--branch") + 1] == gguf.LLAMA_CPP_TAG


def test_a_missing_model_fails_every_check(tmp_path: Path) -> None:
    results = checks.check_candidate(QWEN, tmp_path, FakeRunner())
    assert not any(r.passed for r in results)
    assert "bench.prepare" in results[0].detail


def test_smoke_data_has_both_formats_and_no_eval_questions(tmp_path: Path) -> None:
    sft, dpo = checks.write_smoke_data(tmp_path)
    chat = [json.loads(line) for line in (sft / "train.jsonl").read_text().splitlines()]
    pairs = [json.loads(line) for line in (dpo / "train.jsonl").read_text().splitlines()]
    assert (sft / "valid.jsonl").exists()
    assert {m["role"] for m in chat[0]["messages"]} == {"user", "assistant"}
    assert all(p["chosen"] != p["rejected"] for p in pairs)
    questions = {c["question"].lower() for c in json.loads(EVAL_CASES.read_text())}
    assert not questions & {q.lower() for q, _ in checks._SFT_ROWS}


def test_save_marks_a_candidate_pickable_only_if_every_check_passed(tmp_path: Path) -> None:
    passed = [checks.CheckResult(name, True) for name in checks.CHECKS]
    failed = [*passed[:-1], checks.CheckResult("gguf", False, "no")]
    assert json.loads(checks.save(QWEN, passed, tmp_path).read_text())["pickable"] is True
    assert json.loads(checks.save(QWEN, failed, tmp_path).read_text())["pickable"] is False


def test_train_stats_read_both_trainers_logs() -> None:
    assert checks.parse_train_stats(SAMPLE_SFT_LOG) == {"tokens_per_s": 1250.0}
    assert checks.parse_train_stats(SAMPLE_DPO_LOG) == {"tokens_per_s": 300.5, "peak_mem_gb": 2.104}
    assert checks.parse_train_stats("nothing") == {}


def test_train_stats_ignore_colour_codes() -> None:
    coloured = (
        "\x1b[2m     5\x1b[0m    \x1b[1;32m4.757 ▼\x1b[0m    "
        "\x1b[1m   42\x1b[0m    \x1b[2m  0.0k\x1b[0m"
    )
    assert checks.parse_train_stats(coloured) == {"tokens_per_s": 42.0}


def test_gguf_commands_use_the_pinned_llama_cpp_requirements(tmp_path: Path) -> None:
    command = gguf.convert_command(tmp_path / "src", tmp_path / "hf", tmp_path / "out.gguf")
    assert command[:3] == ["uv", "run", "--no-project"]
    assert str(tmp_path / "src/requirements/requirements-convert_hf_to_gguf.txt") in command
    assert command[-2:] == ["--outtype", "bf16"]
    assert gguf.quantize_command(Path("a"), Path("b")) == ["llama-quantize", "a", "b", "Q4_K_M"]


def test_to_q4_k_m_converts_quantises_and_removes_the_unquantised_file(tmp_path: Path) -> None:
    (gguf.source_dir(tmp_path)).mkdir()
    (gguf.source_dir(tmp_path) / "convert_hf_to_gguf.py").write_text("")
    seen: list[list[str]] = []

    def run(command: list[str], check: bool) -> None:
        assert check
        seen.append(command)
        if "--outfile" in command:
            Path(command[command.index("--outfile") + 1]).write_bytes(b"x")

    out = gguf.to_q4_k_m(
        tmp_path / "hf", tmp_path / "m-Q4_K_M.gguf", models_dir=tmp_path, runner=run
    )

    assert out.name == "m-Q4_K_M.gguf"
    assert [c[0] for c in seen] == ["uv", "llama-quantize"]
    assert not (tmp_path / "m-bf16.gguf").exists()


def test_tool_output_that_is_not_utf8_is_kept_readable() -> None:
    import sys

    script = "import sys; sys.stdout.buffer.write(b'ok \\x94')"
    completed = checks._run([sys.executable, "-c", script])
    assert completed.stdout.startswith("ok ")
