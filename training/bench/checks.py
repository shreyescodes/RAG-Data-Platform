"""Phase 0 checks: can each candidate be loaded, trained and exported?

A candidate that fails a check can still be benchmarked, but it cannot be picked.
For each candidate this checks, on its 4-bit MLX weights:

1. text_only: mlx-lm loads it with no vision parameters and it generates text;
2. thinking_off: with `enable_thinking: false` no reasoning trace is produced;
3. sft_mlx_lm: a 5-step `mlx_lm lora --train --mask-prompt` run saves an adapter;
4. dpo_mlx_lm_lora: a 3-step `mlx_lm_lora.train --train-mode dpo` run saves an adapter;
5. gguf: the SFT adapter fused with `--dequantize`, converted to GGUF, quantised to
   Q4_K_M and run by llama.cpp (the Phase 4 export path).

The smoke-test data is a handful of generic rows, nothing from the eval set.

Usage, from `training/` (results in `bench/out/checks/<key>.json`):

    uv run python -m bench.checks                # every candidate
    uv run python -m bench.checks qwen3.5-2b
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from bench import gguf
from bench.candidates import CANDIDATES, MODELS_DIR, Candidate, get
from bench.prepare import local_snapshot

logger = logging.getLogger(__name__)

OUT_DIR = Path(__file__).with_name("out") / "checks"
CHECKS = ("text_only", "thinking_off", "sft_mlx_lm", "dpo_mlx_lm_lora", "gguf")
_TAIL_CHARS = 1_500

# Loads the model, counts vision parameters, and generates a few tokens.
_LOAD_SCRIPT = """
import json, sys
from mlx.utils import tree_flatten
from mlx_lm import generate, load

path, thinking = sys.argv[1], sys.argv[2] == "1"
model, tokenizer = load(path)
names = [name for name, _ in tree_flatten(model.parameters())]
messages = [{"role": "user", "content": "Reply with the single word OK."}]
extra = {"enable_thinking": False} if thinking else {}
prompt = tokenizer.apply_chat_template(
    messages, add_generation_prompt=True, tokenize=False, **extra
)
output = generate(model, tokenizer, prompt=prompt, max_tokens=24)
print("RESULT " + json.dumps({
    "parameters": len(names),
    "vision_parameters": sum(("vision" in n or "visual" in n) for n in names),
    "prompt_tail": prompt[-80:],
    "output": output,
}))
"""

_SFT_ROWS = [
    ("Translate 'thank you' to French.", "Merci."),
    ("What is 12 plus 30?", "42."),
    ("Name a primary colour.", "Red."),
    ("Spell the word cat backwards.", "tac"),
    ("Is water wet? Answer yes or no.", "Yes."),
    ("Give the plural of mouse.", "Mice."),
    ("What day comes after Monday?", "Tuesday."),
    ("Write the number seven as a digit.", "7"),
]


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _run(command: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        list(command),
        capture_output=True,
        text=True,
        errors="replace",  # llama.cpp can print part of a multi-byte character
        check=False,
        **kwargs,
    )


def _tail(completed: subprocess.CompletedProcess[str]) -> str:
    return (completed.stdout + completed.stderr)[-_TAIL_CHARS:]


def write_smoke_data(directory: Path) -> tuple[Path, Path]:
    """SFT rows in mlx-lm chat format, and DPO rows (chosen = the right answer)."""
    sft, dpo = directory / "sft", directory / "dpo"
    for folder in (sft, dpo):
        folder.mkdir(parents=True, exist_ok=True)
    chat = [
        json.dumps(
            {"messages": [{"role": "user", "content": q}, {"role": "assistant", "content": a}]}
        )
        for q, a in _SFT_ROWS
    ]
    # Each rejected answer is the next row's answer: fluent but wrong.
    wrong = [a for _, a in _SFT_ROWS[1:] + _SFT_ROWS[:1]]
    pairs = [
        json.dumps({"prompt": q, "chosen": a, "rejected": bad})
        for (q, a), bad in zip(_SFT_ROWS, wrong, strict=True)
    ]
    for folder, rows in ((sft, chat), (dpo, pairs)):
        for split in ("train", "valid"):
            (folder / f"{split}.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return sft, dpo


def parse_load_result(output: str) -> dict[str, Any] | None:
    for line in output.splitlines():
        if line.startswith("RESULT "):
            parsed: dict[str, Any] = json.loads(line.removeprefix("RESULT "))
            return parsed
    return None


# mlx-lm 0.32 prints "  <iter>    <loss> <arrow>    <tokens/s>    <trained>k" per report;
# mlx-lm-lora 5.10 prints "..., tok/s <n>, peak_mem <n>GB".
_MLX_LM_REPORT = re.compile(r"^\s*\d+\s+[\d.]+ [▼▲]\s+([\d,]+)\s+[\d.]+k\s*$", re.MULTILINE)
_MLX_LM_LORA_REPORT = re.compile(r"tok/s ([\d.]+), peak_mem ([\d.]+)GB")


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def parse_train_stats(output: str) -> dict[str, float]:
    """Tokens per second (and peak memory, where printed) from the last report line."""
    output = _ANSI.sub("", output)  # mlx-lm colours its table even when piped
    if lora := _MLX_LM_LORA_REPORT.findall(output):
        tokens_per_s, peak_gb = lora[-1]
        return {"tokens_per_s": float(tokens_per_s), "peak_mem_gb": float(peak_gb)}
    if lm := _MLX_LM_REPORT.findall(output):
        return {"tokens_per_s": float(lm[-1].replace(",", ""))}
    return {}


def load_checks(model: Path, candidate: Candidate, runner: Runner = _run) -> list[CheckResult]:
    thinking = "1" if candidate.has_thinking else "0"
    completed = runner([sys.executable, "-c", _LOAD_SCRIPT, str(model), thinking])
    result = parse_load_result(completed.stdout)
    if completed.returncode != 0 or result is None:
        failed = CheckResult("text_only", False, _tail(completed))
        return [failed, CheckResult("thinking_off", False, "model did not load")]
    output = str(result["output"])
    text_only = CheckResult(
        "text_only",
        result["vision_parameters"] == 0 and bool(output.strip()),
        f"{result['parameters']} parameters, {result['vision_parameters']} vision; "
        f"output {output[:60]!r}",
        {k: result[k] for k in ("parameters", "vision_parameters")},
    )
    no_trace = "<think>" not in output and "</think>" not in output
    thinking_off = CheckResult(
        "thinking_off",
        no_trace,
        f"prompt ends {result['prompt_tail'][-40:]!r}"
        if candidate.has_thinking
        else "no thinking mode in this chat template",
    )
    return [text_only, thinking_off]


def sft_command(model: Path, data: Path, adapter: Path) -> list[str]:
    return [
        sys.executable, "-m", "mlx_lm", "lora", "--model", str(model), "--train",
        "--data", str(data), "--mask-prompt", "--iters", "5", "--batch-size", "1",
        "--num-layers", "2", "--max-seq-length", "256", "--steps-per-report", "1",
        "--steps-per-eval", "5", "--val-batches", "1", "--adapter-path", str(adapter),
    ]  # fmt: skip


def dpo_command(model: Path, data: Path, adapter: Path) -> list[str]:
    return [
        sys.executable, "-m", "mlx_lm_lora.train", "--model", str(model), "--train",
        "--train-mode", "dpo", "--beta", "0.1", "--dpo-cpo-loss-type", "sigmoid",
        "--reference-model-path", str(model), "--data", str(data), "--iters", "3",
        "--batch-size", "1", "--num-layers", "2", "--max-seq-length", "256",
        "--steps-per-report", "1", "--steps-per-eval", "3", "--val-batches", "1",
        "--adapter-path", str(adapter),
    ]  # fmt: skip


def train_check(name: str, command: list[str], adapter: Path, runner: Runner) -> CheckResult:
    completed = runner(command)
    saved = (adapter / "adapters.safetensors").exists()
    passed = completed.returncode == 0 and saved
    detail = "adapter saved" if passed else _tail(completed)
    return CheckResult(name, passed, detail, parse_train_stats(completed.stdout + completed.stderr))


def gguf_check(
    model: Path,
    adapter: Path,
    work: Path,
    runner: Runner,
    models_dir: Path = MODELS_DIR,
    original: Path | None = None,
) -> CheckResult:
    """The Phase 4 export path: fuse (de-quantised), convert, quantise, run."""
    if not (adapter / "adapters.safetensors").exists():
        return CheckResult("gguf", False, "no SFT adapter to fuse")
    if original is None:
        return CheckResult("gguf", False, "original weights not downloaded: run bench.prepare")
    source = gguf.source_dir(models_dir)
    fused, bf16, q4 = work / "fused", work / "smoke-bf16.gguf", work / f"smoke-{gguf.QUANT}.gguf"
    fuse = [sys.executable, "-m", "mlx_lm", "fuse", "--model", str(model)]
    fuse += ["--adapter-path", str(adapter), "--save-path", str(fused), "--dequantize"]
    before = [("fuse --dequantize", fuse)]
    if not gguf.has_source(models_dir):
        before.insert(0, ("git clone llama.cpp", gguf.clone_command(source)))
    after = [
        ("convert_hf_to_gguf", gguf.convert_command(source, fused, bf16)),
        ("llama-quantize", gguf.quantize_command(bf16, q4)),
        ("llama-completion", gguf.smoke_command(q4)),
    ]
    if failed := _first_failure(before, runner):
        return failed
    copied = gguf.restore_tokenizer(original, fused)
    if failed := _first_failure(after, runner):
        return failed
    size_gb = q4.stat().st_size / 1e9
    return CheckResult(
        "gguf",
        True,
        f"{gguf.QUANT} {size_gb:.2f} GB ran in llama.cpp; original tokenizer files: "
        + ", ".join(copied),
    )


def _first_failure(steps: list[tuple[str, list[str]]], runner: Runner) -> CheckResult | None:
    for label, command in steps:
        completed = runner(command)
        if completed.returncode != 0:
            return CheckResult("gguf", False, f"{label} failed:\n{_tail(completed)}")
    return None


def check_candidate(
    candidate: Candidate, models_dir: Path = MODELS_DIR, runner: Runner = _run
) -> list[CheckResult]:
    model = candidate.mlx_dir(models_dir)
    if not model.exists():
        return [CheckResult(name, False, f"{model} missing: run bench.prepare") for name in CHECKS]
    results = load_checks(model, candidate, runner)
    with tempfile.TemporaryDirectory(prefix=f"checks-{candidate.key}-") as tmp:
        work = Path(tmp)
        sft_data, dpo_data = write_smoke_data(work)
        sft_adapter, dpo_adapter = work / "sft-adapter", work / "dpo-adapter"
        sft = sft_command(model, sft_data, sft_adapter)
        results.append(train_check("sft_mlx_lm", sft, sft_adapter, runner))
        dpo = dpo_command(model, dpo_data, dpo_adapter)
        results.append(train_check("dpo_mlx_lm_lora", dpo, dpo_adapter, runner))
        original = local_snapshot(candidate)
        results.append(gguf_check(model, sft_adapter, work, runner, models_dir, original))
        shutil.rmtree(work / "fused", ignore_errors=True)
    return results


def save(candidate: Candidate, results: list[CheckResult], out: Path = OUT_DIR) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{candidate.key}.json"
    payload = {
        "candidate": candidate.key,
        "pickable": all(r.passed for r in results),
        "checks": [asdict(r) for r in results],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("keys", nargs="*", help="Candidate keys (default: all).")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for candidate in [get(key) for key in args.keys] or list(CANDIDATES):
        results = check_candidate(candidate)
        for result in results:
            first_line = result.detail.splitlines()[0] if result.detail else ""
            logger.info("%s %-16s %s", "PASS" if result.passed else "FAIL", result.name, first_line)
        logger.info("%s -> %s", candidate.key, save(candidate, results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
