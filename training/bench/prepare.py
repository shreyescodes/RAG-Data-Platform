"""Download each candidate at its pinned revision and quantise it with mlx_lm.convert.

Usage, from `training/` on the Mac:

    uv run python -m bench.prepare                  # every candidate
    uv run python -m bench.prepare qwen3.5-2b       # one candidate

Each output folder gets a `provenance.json` that records where the weights came
from and how they were converted. A folder whose provenance matches is skipped.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.metadata
import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

from bench.candidates import CANDIDATES, MODELS_DIR, Q_BITS, Q_GROUP_SIZE, Q_MODE, Candidate, get

logger = logging.getLogger(__name__)

PROVENANCE = "provenance.json"
# What mlx_lm.convert needs: weights, configs, tokenizer and chat template.
DOWNLOAD_PATTERNS = ["*.json", "*.safetensors", "*.jinja", "*.txt", "*.model"]


def convert_command(source: Path, dest: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "mlx_lm",
        "convert",
        "--hf-path",
        str(source),
        "--mlx-path",
        str(dest),
        "--quantize",
        "--q-bits",
        str(Q_BITS),
        "--q-group-size",
        str(Q_GROUP_SIZE),
        "--q-mode",
        Q_MODE,
    ]


def provenance(candidate: Candidate) -> dict[str, Any]:
    """The fields that decide whether an existing conversion can be reused."""
    return {
        "hf_repo": candidate.hf_repo,
        "revision": candidate.revision,
        "q_bits": Q_BITS,
        "q_group_size": Q_GROUP_SIZE,
        "q_mode": Q_MODE,
        "mlx_lm": importlib.metadata.version("mlx-lm"),
    }


def is_current(dest: Path, expected: dict[str, Any]) -> bool:
    try:
        recorded = json.loads((dest / PROVENANCE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return all(recorded.get(key) == value for key, value in expected.items())


def download(candidate: Candidate) -> Path:
    from huggingface_hub import snapshot_download

    return Path(
        snapshot_download(
            candidate.hf_repo,
            revision=candidate.revision,
            allow_patterns=DOWNLOAD_PATTERNS,
        )
    )


def local_snapshot(candidate: Candidate) -> Path | None:
    """The downloaded original weights, or None if they are not in the local cache."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        path = snapshot_download(
            candidate.hf_repo,
            revision=candidate.revision,
            allow_patterns=DOWNLOAD_PATTERNS,
            local_files_only=True,
        )
    except LocalEntryNotFoundError:
        return None
    return Path(path)


def prepare(candidate: Candidate, models_dir: Path = MODELS_DIR) -> Path:
    dest = candidate.mlx_dir(models_dir)
    expected = provenance(candidate)
    if is_current(dest, expected):
        logger.info("%s: up to date at %s", candidate.key, dest)
        return dest
    if dest.exists():
        raise SystemExit(f"{dest} exists but does not match; remove it and run again")

    logger.info("%s: downloading %s@%s", candidate.key, candidate.hf_repo, candidate.revision)
    source = download(candidate)
    command = convert_command(source, dest)
    logger.info("%s: converting to %s", candidate.key, dest)
    subprocess.run(command, check=True)  # noqa: S603 - fixed argv, no shell

    record = {
        **expected,
        "converted_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "command": ["python", *convert_command(Path("<snapshot>"), Path(dest.name))[1:]],
    }
    (dest / PROVENANCE).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("keys", nargs="*", help="Candidate keys (default: all).")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for candidate in [get(key) for key in args.keys] or list(CANDIDATES):
        prepare(candidate)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
