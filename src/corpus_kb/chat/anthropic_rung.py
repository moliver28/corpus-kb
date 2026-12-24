"""The ``anthropic-api`` rung: a paid API key and one plain tool loop.

Unlike the subscription rung, an explicit ``ANTHROPIC_API_KEY`` is the
POINT here: the [D4] precedence refusal belongs to claude-agent-sdk
only, so this rung reads the key and never refuses it. The corpus read
is the only tool offered, which restricts the model's tool choice by
construction (deny-by-default without a hook engine).

The conversation lives in the client (the API is stateless); the turn
stream maps stream events onto the shared chat event family and ends
with the same receipt fields as every rung.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Protocol, cast
from uuid import uuid4

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.chat.agent_tools import citations_from_contract, run_search
from corpus_kb.chat.anthropic_client import (
    ANTHROPIC_API_KEY_ENV,
    ANTHROPIC_BASE_URL_ENV,
    ANTHROPIC_MODEL_ENV,
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_BASE_URL,
    MessagesClient,
    api_key_or_error,
)
from corpus_kb.chat.anthropic_sse import (
    StreamDelta,
    StreamError,
    StreamEvent,
    StreamToolUse,
    TurnDone,
)
from corpus_kb.chat.events import (
    ChatActivity,
    ChatCitation,
    ChatDelta,
    ChatEnvelope,
    ChatEvent,
    ChatWarning,
)
from corpus_kb.chat.session import AgentClient, ChatSession, TurnStream
from corpus_kb.chat.settings import ChatSettings

__all__ = ["build_session", "corpus_tool_definition"]

_SEARCH_TOOL_NAME = "search"
_SEARCH_TOOL_DESCRIPTION = (
    "Search the user's corpus. Returns the top chunks with ids, titles, "
    "snippets, and scores. Read-only."
)
_SEARCH_INPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "k": {"type": "integer", "minimum": 1},
    },
    "required": ["query"],
}
_SYSTEM_PROMPT = (
    "You answer questions about the user's corpus. Search the corpus before "
    "you answer, and cite the chunks you used by title. Say so when the "
    "corpus holds no answer. Never claim a source the search did not return."
)


class RungClient(Protocol):
    """The client surface this rung adds to ``AgentClient``."""

    async def connect(self) -> None: ...

    async def query(self, prompt: str) -> None: ...

    def receive_response(self) -> AsyncIterator[StreamEvent]: ...

    async def send_tool_results(self, results: list[tuple[str, str, bool]]) -> None: ...

    async def interrupt(self) -> None: ...

    async def disconnect(self) -> None: ...


def corpus_tool_definition() -> dict[str, object]:
    """The one tool the model may choose: the read-only corpus search."""
    return {
        "name": _SEARCH_TOOL_NAME,
        "description": _SEARCH_TOOL_DESCRIPTION,
        "input_schema": _SEARCH_INPUT_SCHEMA,
    }


def _client_settings() -> tuple[str, str, str]:
    """(api key, model, base url) from the environment, key required."""
    key = api_key_or_error(os.environ.get(ANTHROPIC_API_KEY_ENV))
    model = os.environ.get(ANTHROPIC_MODEL_ENV, "").strip() or DEFAULT_ANTHROPIC_MODEL
    base_url = os.environ.get(ANTHROPIC_BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL
    return key, model, base_url


def build_session(
    settings: ChatSettings,
    config: dict[str, object],
    pg_pool: asyncpg.Pool,
    resume: str | None = None,
) -> ChatSession:
    """Create one anthropic-api session; the key is read, never refused."""
    key, model, base_url = _client_settings()
    session_id = resume or str(uuid4())
    client = MessagesClient(
        api_key=key,
        model=model,
        system=_SYSTEM_PROMPT,
        tools=[corpus_tool_definition()],
        base_url=base_url,
    )
    return ChatSession(
        session_id=session_id,
        backend="anthropic-api",
        client=client,
        turn_stream=_turn_stream(config, pg_pool, model, session_id, settings.anthropic.max_turns),
        ttl_s=settings.session_ttl_s,
    )


def _turn_stream(
    config: dict[str, object],
    pg_pool: asyncpg.Pool,
    model: str,
    session_id: str,
    max_turns: int,
) -> TurnStream:
    """The Messages API turn: stream, run the one tool, stream again."""

    async def turn(
        client: AgentClient,
        text: str,
        history: list[dict[str, str]],
        k: int | None,
    ) -> AsyncIterator[ChatEvent]:
        api = cast(RungClient, client)
        started = time.monotonic()
        citations: list[ChatCitation] = []
        failed = False
        num_turns = 0
        stop_reason = ""
        await api.query(text)
        while True:
            if num_turns >= max_turns:
                yield ChatWarning(
                    "The tool loop stopped at the turn cap "
                    f"({max_turns} turns). Ask again to continue."
                )
                break
            num_turns += 1
            calls: list[StreamToolUse] = []
            async for event in api.receive_response():
                if isinstance(event, StreamDelta):
                    yield ChatDelta(event.text)
                elif isinstance(event, StreamToolUse):
                    calls.append(event)
                elif isinstance(event, StreamError):
                    failed = True
                    yield ChatWarning(event.message)
                elif isinstance(event, TurnDone):
                    stop_reason = event.stop_reason
            if failed or not calls:
                break
            results: list[tuple[str, str, bool]] = []
            for call in calls:
                payload = await run_search(pg_pool, config, call.arguments)
                tool_text, is_error = _tool_text(payload)
                rows = _contract_rows(tool_text)
                citations.extend(citations_from_contract(rows))
                count = _row_count(rows)
                yield ChatActivity("search", f"Read {count} chunks", count)
                results.append((call.tool_id, tool_text, is_error))
            await api.send_tool_results(results)
        yield _receipt(
            started,
            model,
            citations,
            session_id,
            num_turns,
            stop_reason,
            failed,
        )

    return turn


def _tool_text(payload: dict[str, object]) -> tuple[str, bool]:
    """The text and error flag from the search tool-result shape."""
    content = payload.get("content")
    text = ""
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                text = block["text"]
                break
    return text, payload.get("is_error") is True


def _contract_rows(tool_text: str) -> dict[str, object]:
    """The output contract when the text is one, else an empty object."""
    try:
        parsed = json.loads(tool_text)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _row_count(rows: dict[str, object]) -> int:
    results = rows.get("results")
    return len(results) if isinstance(results, list) else 0


def _receipt(
    started: float,
    model: str,
    citations: list[ChatCitation],
    session_id: str,
    num_turns: int,
    stop_reason: str,
    failed: bool,
) -> ChatEnvelope:
    """One honest anthropic-api turn receipt (same fields as every rung)."""
    return ChatEnvelope(
        session_id=session_id,
        backend="anthropic-api",
        num_turns=num_turns,
        duration_ms=int((time.monotonic() - started) * 1000),
        is_error=failed,
        terminal_reason="error" if failed else (stop_reason or "completed"),
        total_cost_usd=None,
        model_usage={"model": model},
        model=model,
        citations=citations,
    )
