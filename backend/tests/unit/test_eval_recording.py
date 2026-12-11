import pytest

from app.core.exceptions import LLMError
from app.rag.sql_generator import PURPOSE, SQLGenerationOutput
from app.services.llm import InvalidJSONReplyError
from app.services.structured_output import StructuredOutputExtractor
from eval.recording import RecordedCall, RecordingChatModel, first_reply_valid, first_sql_call
from eval.run import CaseResult, render_markdown
from tests.fakes import FakeChatModel, sql_reply


def _sql_call(reply: str | None, error: str | None = None) -> RecordedCall:
    return RecordedCall(purpose=PURPOSE, system="s", user="u", reply=reply, error=error)


async def test_recorder_passes_calls_through_and_keeps_them() -> None:
    inner = FakeChatModel(sql="SELECT 1")
    recorder = RecordingChatModel(inner)

    reply = await recorder.complete(system="sys", user="question", purpose=PURPOSE)

    assert reply == sql_reply("SELECT 1")
    assert recorder.calls == [
        RecordedCall(purpose=PURPOSE, system="sys", user="question", reply=reply)
    ]
    assert inner.calls[0]["purpose"] == PURPOSE
    assert recorder.model == inner.model  # other attributes are the real client's


async def test_recorder_notes_the_error_and_reraises() -> None:
    recorder = RecordingChatModel(FakeChatModel(fail_with=LLMError("down")))

    with pytest.raises(LLMError):
        await recorder.complete(system="s", user="u", purpose=PURPOSE)

    assert recorder.calls[0].reply is None
    assert recorder.calls[0].error == "LLMError"


async def test_recorder_closes_the_real_client() -> None:
    closed: list[bool] = []

    class Closable(FakeChatModel):
        async def aclose(self) -> None:
            closed.append(True)

    await RecordingChatModel(Closable()).aclose()
    await RecordingChatModel(FakeChatModel()).aclose()  # no aclose: nothing to do
    assert closed == [True]


def test_first_sql_call_skips_other_purposes() -> None:
    analysis = RecordedCall(purpose="analysis", system="s", user="u", reply="{}")
    sql = _sql_call(sql_reply("SELECT 1"))
    assert first_sql_call([analysis, sql, _sql_call("x")]) is sql
    assert first_sql_call([analysis]) is None


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (_sql_call(sql_reply("SELECT 1")), True),
        (_sql_call("```json\n" + sql_reply("SELECT 1") + "\n```"), True),
        (_sql_call("SELECT 1"), False),
        (_sql_call('{"answerable": true, "sql": null, "explanation": "x"}'), False),
        (_sql_call(None, error=InvalidJSONReplyError.__name__), False),
        (_sql_call(None, error="LLMError"), None),  # an outage is not a JSON verdict
        (None, None),  # served from a cache
    ],
)
def test_first_reply_valid(call: RecordedCall | None, expected: bool | None) -> None:
    assert first_reply_valid(call) is expected


async def test_a_retried_reply_counts_as_invalid_on_the_first_try() -> None:
    inner = FakeChatModel(replies={PURPOSE: ["not json", sql_reply("SELECT 1")]})
    recorder = RecordingChatModel(inner)
    extractor = StructuredOutputExtractor(recorder, max_attempts=3, mode="prompt")

    extraction = await extractor.extract(
        SQLGenerationOutput, system="sys", user="question", purpose=PURPOSE
    )

    assert extraction.retries == 1
    assert first_reply_valid(first_sql_call(recorder.calls)) is False


def _result(case_id: str, sql_ms: float | None, valid: bool | None) -> CaseResult:
    return CaseResult(
        id=case_id,
        kind="accuracy",
        question="q",
        passed=True,
        reason="ok",
        success=True,
        latency_s=1.0,
        rows=1,
        tables=[],
        agent_flow={},
        sql="SELECT 1",
        answer=None,
        error=None,
        sql_ms=sql_ms,
        json_first_try=valid,
    )


def test_report_shows_json_validity_and_sql_latency() -> None:
    results = [_result("a", 100.0, True), _result("b", 300.0, False), _result("c", None, None)]
    meta = {
        "date": "d",
        "model": "m",
        "endpoint": "local",
        "embedding_model": "e",
        "retrieval": "hybrid",
        "verification": "heuristic",
        "sql_only": True,
        "structured_output": "prompt",
    }

    report = render_markdown(results, meta)

    assert "valid JSON in 1/2 cases (`prompt` mode)" in report
    assert "p50 100 ms, p95 300 ms over 2 cases" in report


def test_report_without_the_new_fields_is_unchanged() -> None:
    meta = {
        "date": "d",
        "model": "m",
        "endpoint": "remote",
        "embedding_model": "e",
        "retrieval": "hybrid",
        "verification": "hybrid",
    }
    report = render_markdown([_result("a", None, None)], meta)
    assert "Structured output" not in report
    assert "SQL generation:" not in report
