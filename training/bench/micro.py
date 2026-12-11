"""Micro-benchmark: stream the 50 SQL prompts and time the model itself.

Each prompt is the exact system and user message the pipeline sends for SQL
generation (saved by `eval.run --prompts-out`). For every request this records
the time to the first token and the token counts the server reports, and
derives:

- prompt tokens per second: uncached prompt tokens / time to first token, only for
  requests with at least 256 uncached tokens (servers cache the shared system
  prompt, so a few uncached tokens give a meaningless rate);
- decode tokens per second: (completion tokens - 1) / (last token - first token).

Both are client-side figures, measured the same way for every server.
"""

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

# The pipeline's own limit for SQL generation (backend/app/rag/sql_generator.py).
SQL_MAX_TOKENS = 2_000
MIN_UNCACHED_FOR_PREFILL = 256


@dataclass(frozen=True)
class Prompt:
    id: str
    system: str
    user: str


WARM_UP = Prompt(id="warm-up", system="You are a helpful assistant.", user="Say OK.")


@dataclass(frozen=True)
class Sample:
    id: str
    ttft_s: float
    total_s: float
    prompt_tokens: int | None
    cached_tokens: int
    completion_tokens: int | None
    # Characters of reasoning the server returned; must be 0 with thinking off.
    reasoning_chars: int
    content: str

    @property
    def uncached_tokens(self) -> int | None:
        return None if self.prompt_tokens is None else self.prompt_tokens - self.cached_tokens

    @property
    def prompt_tps(self) -> float | None:
        uncached = self.uncached_tokens
        if uncached is None or uncached < MIN_UNCACHED_FOR_PREFILL or self.ttft_s <= 0:
            return None
        return uncached / self.ttft_s

    @property
    def decode_tps(self) -> float | None:
        decode_s = self.total_s - self.ttft_s
        if not self.completion_tokens or self.completion_tokens < 2 or decode_s <= 0:
            return None
        return (self.completion_tokens - 1) / decode_s

    def as_dict(self) -> dict[str, Any]:
        derived = {"prompt_tps": self.prompt_tps, "decode_tps": self.decode_tps}
        return {**asdict(self), "uncached_tokens": self.uncached_tokens, **derived}


def load_prompts(path: Path) -> list[Prompt]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Prompt(**json.loads(line)) for line in lines if line.strip()]


def _events(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    for line in lines:
        if not line.startswith("data:"):
            continue
        data = line.removeprefix("data:").strip()
        if data == "[DONE]":
            return
        event: dict[str, Any] = json.loads(data)
        yield event


def stream_once(
    client: httpx.Client,
    base_url: str,
    model: str,
    prompt: Prompt,
    *,
    max_tokens: int = SQL_MAX_TOKENS,
    clock: Callable[[], float] = time.perf_counter,
) -> Sample:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user},
        ],
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    started = clock()
    first: float | None = None
    usage: dict[str, Any] = {}
    content: list[str] = []
    reasoning = 0
    with client.stream("POST", f"{base_url}/chat/completions", json=body) as response:
        response.raise_for_status()
        for event in _events(response.iter_lines()):
            usage = event.get("usage") or usage
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or {}
                text = delta.get("content") or ""
                thought = delta.get("reasoning_content") or delta.get("reasoning") or ""
                if first is None and (text or thought):
                    first = clock()
                content.append(text)
                reasoning += len(thought)
    finished = clock()
    details = usage.get("prompt_tokens_details") or {}
    return Sample(
        id=prompt.id,
        ttft_s=(first or finished) - started,
        total_s=finished - started,
        prompt_tokens=usage.get("prompt_tokens"),
        cached_tokens=details.get("cached_tokens") or 0,
        completion_tokens=usage.get("completion_tokens"),
        reasoning_chars=reasoning,
        content="".join(content),
    )


def run(
    base_url: str,
    model: str,
    prompts: Sequence[Prompt],
    *,
    timeout_s: float = 120.0,
    stream: Callable[..., Sample] = stream_once,
) -> list[Sample]:
    """One warm-up request (not recorded), then every prompt once, in order.

    The warm-up loads the model and compiles kernels with an unrelated prompt, so
    the first measured prompt is not already in the server's cache.
    """
    with httpx.Client(timeout=timeout_s) as client:
        if prompts:
            stream(client, base_url, model, WARM_UP, max_tokens=8)
        return [stream(client, base_url, model, prompt) for prompt in prompts]


def _median(values: Iterable[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return statistics.median(present) if present else None


def summarise(samples: Sequence[Sample]) -> dict[str, Any]:
    return {
        "requests": len(samples),
        "ttft_ms_p50": _ms(_median(s.ttft_s for s in samples)),
        "prompt_tps_p50": _median(s.prompt_tps for s in samples),
        "prompt_tps_requests": sum(s.prompt_tps is not None for s in samples),
        "decode_tps_p50": _median(s.decode_tps for s in samples),
        "reasoning_chars": sum(s.reasoning_chars for s in samples),
    }


def _ms(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds * 1000, 1)
