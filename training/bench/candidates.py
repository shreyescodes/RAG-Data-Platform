"""The base models benchmarked in Phase 0, pinned to exact Hugging Face revisions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MODELS_DIR = REPO_ROOT / "models"

# Every candidate is quantised the same way, so the comparison is fair.
Q_BITS = 4
Q_GROUP_SIZE = 64
Q_MODE = "affine"


@dataclass(frozen=True)
class Candidate:
    key: str
    label: str
    hf_repo: str
    revision: str
    licence: str
    # Qwen3.5's chat template can emit a reasoning trace; it must be switched off.
    has_thinking: bool

    @property
    def quantisation(self) -> str:
        return f"{Q_BITS}-bit {Q_MODE}, group size {Q_GROUP_SIZE}"

    def mlx_dir(self, models_dir: Path = MODELS_DIR) -> Path:
        return models_dir / f"{self.key}-{Q_BITS}bit"


CANDIDATES: tuple[Candidate, ...] = (
    Candidate(
        key="qwen2.5-coder-1.5b",
        label="Qwen2.5-Coder-1.5B-Instruct",
        hf_repo="Qwen/Qwen2.5-Coder-1.5B-Instruct",
        revision="2e1fd397ee46e1388853d2af2c993145b0f1098a",
        licence="Apache-2.0",
        has_thinking=False,
    ),
    Candidate(
        key="qwen3.5-2b",
        label="Qwen3.5-2B",
        hf_repo="Qwen/Qwen3.5-2B",
        revision="15852e8c16360a2fea060d615a32b45270f8a8fc",
        licence="Apache-2.0",
        has_thinking=True,
    ),
    Candidate(
        key="qwen3.5-4b",
        label="Qwen3.5-4B",
        hf_repo="Qwen/Qwen3.5-4B",
        revision="851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a",
        licence="Apache-2.0",
        has_thinking=True,
    ),
)


def get(key: str) -> Candidate:
    for candidate in CANDIDATES:
        if candidate.key == key:
            return candidate
    known = ", ".join(c.key for c in CANDIDATES)
    raise KeyError(f"unknown candidate {key!r}; known: {known}")
