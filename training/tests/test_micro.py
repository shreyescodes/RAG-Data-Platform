from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from bench import micro
from bench.micro import Prompt, Sample

PROMPT = Prompt(id="case", system="sys", user="question")


def _sse(*events: dict[str, Any]) -> bytes:
    lines = [f"data: {json.dumps(e)}\n\n" for e in events] + ["data: [DONE]\n\n"]
    return "".join(lines).encode()


def _delta(text: str = "", reasoning: str = "") -> dict[str, Any]:
    delta = {"content": text} if text else {}
    if reasoning:
        delta["reasoning_content"] = reasoning
    return {"choices": [{"delta": delta}]}


def _client(body: bytes, seen: list[dict[str, Any]]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def _ticks(*values: float) -> Iterator[float]:
    return iter(values)


def test_stream_once_times_the_first_token_and_reads_usage() -> None:
    usage = {
        "prompt_tokens": 1_000,
        "completion_tokens": 41,
        "prompt_tokens_details": {"cached_tokens": 200},
    }
    body = _sse({"choices": [{"delta": {"role": "assistant"}}]}, _delta('{"a"'), _delta(": 1}"),
                {"choices": [], "usage": usage})  # fmt: skip
    seen: list[dict[str, Any]] = []
    # started, first token, finished
    clock = _ticks(10.0, 10.5, 12.5).__next__

    sample = micro.stream_once(_client(body, seen), "http://x/v1", "m", PROMPT, clock=clock)

    assert sample.ttft_s == pytest.approx(0.5)
    assert sample.total_s == pytest.approx(2.5)
    assert sample.content == '{"a": 1}'
    assert sample.prompt_tps == pytest.approx(800 / 0.5)  # cached tokens excluded
    assert sample.decode_tps == pytest.approx(40 / 2.0)
    assert sample.reasoning_chars == 0
    request = seen[0]
    assert request["stream"] is True
    assert request["stream_options"] == {"include_usage": True}
    assert request["temperature"] == 0.0
    assert request["max_tokens"] == micro.SQL_MAX_TOKENS
    assert request["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "question"},
    ]


def test_stream_once_counts_reasoning_so_thinking_mode_is_caught() -> None:
    body = _sse(_delta(reasoning="Let me think"), _delta("{}"))
    clock = _ticks(0.0, 0.1, 0.2).__next__

    sample = micro.stream_once(_client(body, []), "http://x/v1", "m", PROMPT, clock=clock)

    assert sample.reasoning_chars == len("Let me think")
    assert sample.prompt_tokens is None
    assert sample.prompt_tps is None  # the server reported no usage
    assert sample.decode_tps is None


def test_stream_once_raises_on_an_http_error() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500)))
    with pytest.raises(httpx.HTTPStatusError):
        micro.stream_once(client, "http://x/v1", "m", PROMPT)


def _sample(ttft: float, total: float, completion: int | None = 11) -> Sample:
    return Sample("c", ttft, total, 100, 0, completion, 0, "")


@pytest.mark.parametrize(
    ("sample", "decode"),
    [
        (_sample(0.5, 1.5), 10.0),
        (_sample(0.5, 1.5, completion=1), None),  # one token: no decode interval
        (_sample(0.5, 0.5), None),
        (_sample(0.5, 1.5, completion=None), None),
    ],
)
def test_decode_rate_needs_two_tokens_and_time(sample: Sample, decode: float | None) -> None:
    assert sample.decode_tps == decode


def test_run_warms_up_once_and_then_sends_every_prompt() -> None:
    calls: list[tuple[str, int]] = []

    def fake_stream(
        _client: httpx.Client, _url: str, _model: str, prompt: Prompt, max_tokens: int = 0
    ) -> Sample:
        calls.append((prompt.id, max_tokens))
        return _sample(0.1, 0.2)

    prompts = [Prompt("a", "s", "u"), Prompt("b", "s", "u")]
    samples = micro.run("http://x/v1", "m", prompts, stream=fake_stream)

    assert calls == [("warm-up", 8), ("a", 0), ("b", 0)]  # never a measured prompt
    assert len(samples) == 2


def test_summarise_takes_medians_and_totals_reasoning() -> None:
    samples = [_sample(0.1, 1.1), _sample(0.3, 1.3), _sample(0.2, 2.2)]
    summary = micro.summarise(samples)
    assert summary["requests"] == 3
    assert summary["ttft_ms_p50"] == 200.0
    assert summary["decode_tps_p50"] == pytest.approx(10.0)
    assert summary["reasoning_chars"] == 0
    assert micro.summarise([])["ttft_ms_p50"] is None


def test_load_prompts_reads_json_lines(tmp_path: Path) -> None:
    path = tmp_path / "prompts.jsonl"
    path.write_text(json.dumps({"id": "a", "system": "s", "user": "u"}) + "\n\n")
    assert micro.load_prompts(path) == [Prompt("a", "s", "u")]


def test_prompt_rate_needs_enough_uncached_tokens() -> None:
    mostly_cached = Sample("c", 0.1, 1.0, 1_000, 990, 20, 0, "")
    fresh = Sample("c", 0.5, 1.5, 1_000, 200, 20, 0, "")
    assert mostly_cached.uncached_tokens == 10
    assert mostly_cached.prompt_tps is None
    assert fresh.prompt_tps == pytest.approx(800 / 0.5)
    assert micro.summarise([mostly_cached, fresh])["prompt_tps_requests"] == 1
