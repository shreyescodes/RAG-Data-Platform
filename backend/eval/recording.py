"""Record what the evaluation sends to the model and what comes back.

`RecordingChatModel` wraps the real client without changing its behaviour. The
evaluation uses the record to report whether each case's first SQL reply was
valid JSON, and to save the exact SQL prompts for the local benchmark in
`training/bench/`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.rag.sql_generator import PURPOSE as SQL_PURPOSE
from app.rag.sql_generator import SQLGenerationOutput
from app.services.llm import ChatModel, InvalidJSONReplyError
from app.services.structured_output import extract_json_text


@dataclass(slots=True)
class RecordedCall:
    purpose: str
    system: str
    user: str
    reply: str | None = None
    # Set when the call raised; "InvalidJSONReplyError" means the server refused the JSON.
    error: str | None = None


class RecordingChatModel:
    def __init__(self, inner: ChatModel) -> None:
        self.inner = inner
        self.calls: list[RecordedCall] = []

    def __getattr__(self, name: str) -> Any:
        # Anything else (model name, probe, ...) is the real client's.
        return getattr(self.inner, name)

    async def complete(
        self,
        *,
        system: str,
        user: str,
        temperature: float = 0.0,
        max_tokens: int = 512,
        json_mode: bool = False,
        json_schema: Mapping[str, Any] | None = None,
        purpose: str = "general",
    ) -> str:
        call = RecordedCall(purpose=purpose, system=system, user=user)
        self.calls.append(call)
        try:
            call.reply = await self.inner.complete(
                system=system,
                user=user,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                json_schema=json_schema,
                purpose=purpose,
            )
        except Exception as exc:
            call.error = type(exc).__name__
            raise
        return call.reply

    async def aclose(self) -> None:
        close = getattr(self.inner, "aclose", None)
        if close is not None:
            await close()


def first_sql_call(calls: Sequence[RecordedCall]) -> RecordedCall | None:
    return next((call for call in calls if call.purpose == SQL_PURPOSE), None)


def first_reply_valid(call: RecordedCall | None) -> bool | None:
    """Whether the first SQL reply parsed into `SQLGenerationOutput`, the extractor's own test.

    None when there is nothing to score: the SQL came from a cache, or the call
    failed for a reason other than invalid JSON (a timeout, an outage).
    """
    if call is None:
        return None
    if call.reply is None:
        return False if call.error == InvalidJSONReplyError.__name__ else None
    try:
        SQLGenerationOutput.model_validate_json(extract_json_text(call.reply))
    except ValidationError:
        return False
    return True
