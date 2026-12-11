"""GGUF conversion with llama.cpp, pinned to the build Homebrew installed.

`convert_hf_to_gguf.py` is not shipped with the Homebrew bottle, so the source
is fetched at the matching tag. Its Python requirements (an older transformers
and numpy than mlx-lm uses) run in a throwaway uv environment built from
llama.cpp's own requirements file, so they never touch the training project.

Usage, from `training/` (writes `models/<key>-Q4_K_M.gguf`):

    uv run python -m bench.gguf                 # every candidate, from its HF snapshot
    uv run python -m bench.gguf qwen3.5-2b
"""

from __future__ import annotations

import argparse
import logging
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bench.candidates import CANDIDATES, MODELS_DIR, Candidate, get

logger = logging.getLogger(__name__)

# Homebrew's llama.cpp 1.0.0 is build 12359 (commit b1b770d90).
LLAMA_CPP_TAG = "b12359"
LLAMA_CPP_REPO = "https://github.com/ggml-org/llama.cpp"
QUANT = "Q4_K_M"
TOKENIZER_FILES = (
    "tokenizer.json", "tokenizer_config.json", "tokenizer.model", "vocab.json", "merges.txt",
    "special_tokens_map.json", "added_tokens.json", "chat_template.jinja",
)  # fmt: skip
Runner = Callable[..., Any]


def source_dir(models_dir: Path = MODELS_DIR) -> Path:
    return models_dir / f"llama.cpp-{LLAMA_CPP_TAG}"


def has_source(models_dir: Path = MODELS_DIR) -> bool:
    return (source_dir(models_dir) / "convert_hf_to_gguf.py").exists()


def clone_command(dest: Path) -> list[str]:
    return ["git", "clone", "--depth", "1", "--branch", LLAMA_CPP_TAG, LLAMA_CPP_REPO, str(dest)]


def fetch_source(models_dir: Path = MODELS_DIR, runner: Runner = subprocess.run) -> Path:
    dest = source_dir(models_dir)
    if not has_source(models_dir):
        runner(clone_command(dest), check=True)
    return dest


def restore_tokenizer(original: Path, fused: Path) -> list[str]:
    """Copy the base model's own tokenizer files over the fused model's; returns their names.

    LoRA never changes the tokenizer. `mlx_lm fuse` re-saves it with transformers 5,
    whose tokenizer_config.json (extra special tokens as a list) the converter's
    pinned transformers 4.57 cannot read, so the original files are used instead.
    """
    copied = []
    for name in TOKENIZER_FILES:
        if (original / name).is_file():
            shutil.copyfile(original / name, fused / name)
            copied.append(name)
    return copied


def convert_command(source: Path, hf_dir: Path, outfile: Path, outtype: str = "bf16") -> list[str]:
    requirements = source / "requirements" / "requirements-convert_hf_to_gguf.txt"
    return [
        "uv", "run", "--no-project", "--python", "3.12",
        "--with-requirements", str(requirements),
        "--with", str(source / "gguf-py"),
        "python", str(source / "convert_hf_to_gguf.py"), str(hf_dir),
        "--outfile", str(outfile), "--outtype", outtype,
    ]  # fmt: skip


def quantize_command(unquantised: Path, outfile: Path) -> list[str]:
    return ["llama-quantize", str(unquantised), str(outfile), QUANT]


def smoke_command(gguf: Path) -> list[str]:
    """A few greedy tokens: proves llama.cpp can load and run the file."""
    return ["llama-completion", "-m", str(gguf), "-p", "Hello", "-n", "8", "--temp", "0"]


def to_q4_k_m(
    hf_dir: Path, outfile: Path, *, models_dir: Path = MODELS_DIR, runner: Runner = subprocess.run
) -> Path:
    """HF-format weights to a Q4_K_M GGUF, via an unquantised GGUF that is then removed."""
    source = fetch_source(models_dir, runner)
    unquantised = outfile.with_name(outfile.name.replace(QUANT, "bf16"))
    runner(convert_command(source, hf_dir, unquantised), check=True)
    runner(quantize_command(unquantised, outfile), check=True)
    unquantised.unlink(missing_ok=True)
    return outfile


def base_gguf(candidate: Candidate, models_dir: Path = MODELS_DIR) -> Path:
    """The base model as Q4_K_M, converted from its original (unquantised) weights."""
    from bench.prepare import download

    outfile = models_dir / f"{candidate.key}-{QUANT}.gguf"
    if outfile.exists():
        logger.info("%s: %s exists", candidate.key, outfile.name)
        return outfile
    return to_q4_k_m(download(candidate), outfile, models_dir=models_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("keys", nargs="*", help="Candidate keys (default: all).")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for candidate in [get(key) for key in args.keys] or list(CANDIDATES):
        base_gguf(candidate)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
