"""Anthropic API rung tests (issue #428).

The fake client scripts stream events exactly like the claude rung's
FakeAgentClient: no network, no live API. The last class drives the real
MessagesClient over an httpx MockTransport to pin the request shape and
the SSE mapping.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest

from corpus_kb.chat import enabled_rung
from corpus_kb.chat.anthropic_client import MessagesClient
from corpus_kb.chat.anthropic_rung import _turn_stream, build_session
from corpus_kb.chat.anthropic_sse import (
    StreamDelta,
    StreamError,
    StreamToolUse,
    TurnDone,
    stream_events,
)
from corpus_kb.chat.events import ChatActivity, ChatDelta, ChatEnvelope, ChatWarning
from corpus_kb.chat.session import ChatSession
from corpus_kb.chat.settings import read_chat_settings
from corpus_kb.config import get_default_config
from corpus_kb.errors import DependencyMissingError


class FakeApiClient:
    """The rung client surface with a scripted response per call."""

    def __init__(self, script: list[list[object]]) -> None:
        self.script = script
        self.queries: list[str] = []
        self.results: list[tuple[str, str, bool]] = []
        self.calls = 0
        self.interrupts = 0
        self.disconnects = 0

    async def connect(self) -> None:
        return None

    async def query(self, prompt: str) -> None:
        self.queries.append(prompt)

    def receive_response(self) -> AsyncIterator[object]:
        return self._next()

    async def _next(self) -> AsyncIterator[object]:
        batch = self.script[self.calls]
        self.calls += 1
        for event in batch:
            yield event

    async def send_tool_results(self, results: list[tuple[str, str, bool]]) -> None:
        self.results.extend(results)

    async def interrupt(self) -> None:
        self.interrupts += 1

    async def disconnect(self) -> None:
        self.disconnects += 1


def _settings() -> object:
    config = get_default_config()
    chat = config["chat"]
    assert isinstance(chat, dict)
    chat["enabled"] = True
    chat["backend"] = "anthropic-api"
    return read_chat_settings(config)


def _session(script: list[list[object]], max_turns: int = 20) -> tuple[ChatSession, FakeApiClient]:
    client = FakeApiClient(script)
    turn = _turn_stream({}, None, "claude-test", "sid-1", max_turns)  # type: ignore[arg-type]
    session = ChatSession("sid-1", "anthropic-api", client, turn, ttl_s=60)
    return session, client


async def _collect(session: ChatSession, text: str) -> list[object]:
    return [event async for event in session.send(text)]


def _contract(count: int) -> str:
    rows = [
        {
            "chunk_id": f"c{index}",
            "doc_id": "d1",
            "source": "Doc",
            "file_path": "/corpus/doc.md",
            "text": "snippet",
            "score": 0.5,
        }
        for index in range(count)
    ]
    return json.dumps({"results": rows, "degraded": False, "note": None})


class TestRungSelection:
    def test_anthropic_api_no_longer_refuses(self) -> None:
        config = get_default_config()
        chat = config["chat"]
        assert isinstance(chat, dict)
        chat["enabled"] = True
        chat["backend"] = "anthropic-api"
        assert enabled_rung(config) == "anthropic-api"

    def test_missing_key_is_the_typed_refusal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        with pytest.raises(DependencyMissingError, match="ANTHROPIC_API_KEY"):
            build_session(_settings(), {}, None)  # type: ignore[arg-type]

    def test_key_is_read_not_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # [D4] stays with the subscription rung: this rung wants the key.
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        session = build_session(_settings(), {}, None)  # type: ignore[arg-type]
        assert session.backend == "anthropic-api"
        asyncio.run(session.aclose())


class TestTurnMapping:
    def test_text_turn_receipts_success(self) -> None:
        session, client = _session(
            [[StreamDelta("Hello "), StreamDelta("there."), TurnDone("end_turn")]]
        )
        events = asyncio.run(_collect(session, "hi"))
        deltas = [event for event in events if isinstance(event, ChatDelta)]
        assert "".join(delta.text for delta in deltas) == "Hello there."
        envelope = events[-1]
        assert isinstance(envelope, ChatEnvelope)
        assert envelope.backend == "anthropic-api"
        assert envelope.model == "claude-test"
        assert envelope.num_turns == 1
        assert envelope.is_error is False
        assert envelope.terminal_reason == "end_turn"
        assert client.queries == ["hi"]

    def test_tool_loop_searches_then_answers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        session, client = _session(
            [
                [StreamToolUse("t1", "search", {"query": "q"}), TurnDone("tool_use")],
                [StreamDelta("The answer."), TurnDone("end_turn")],
            ]
        )

        async def fake_search(pool: object, config: object, args: dict[str, object]) -> object:
            assert args == {"query": "q"}
            return {"content": [{"type": "text", "text": _contract(2)}]}

        monkeypatch.setattr("corpus_kb.chat.anthropic_rung.run_search", fake_search)
        events = asyncio.run(_collect(session, "question"))
        activities = [event for event in events if isinstance(event, ChatActivity)]
        assert activities and activities[0].chunk_count == 2
        envelope = events[-1]
        assert isinstance(envelope, ChatEnvelope)
        assert len(envelope.citations) == 2
        assert envelope.num_turns == 2
        assert client.results and client.results[0][0] == "t1"

    def test_tool_loop_caps_at_max_turns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        session, client = _session(
            [
                [StreamToolUse("t1", "search", {"query": "q"})],
                [StreamToolUse("t2", "search", {"query": "q"})],
                [StreamToolUse("t3", "search", {"query": "q"})],
            ],
            max_turns=2,
        )

        async def fake_search(pool: object, config: object, args: dict[str, object]) -> object:
            return {"content": [{"type": "text", "text": _contract(1)}]}

        monkeypatch.setattr("corpus_kb.chat.anthropic_rung.run_search", fake_search)
        events = asyncio.run(_collect(session, "question"))
        warnings = [event for event in events if isinstance(event, ChatWarning)]
        assert warnings and "turn cap" in warnings[0].text
        envelope = events[-1]
        assert isinstance(envelope, ChatEnvelope)
        assert envelope.num_turns == 2
        # The third scripted page must stay unconsumed: the cap, not the
        # script, ended the loop.
        assert client.calls == 2

    def test_stream_error_warns_and_marks_the_receipt(self) -> None:
        session, _ = _session([[StreamError("boom"), TurnDone("error")]])
        events = asyncio.run(_collect(session, "hi"))
        warnings = [event for event in events if isinstance(event, ChatWarning)]
        assert warnings and warnings[0].text == "boom"
        envelope = events[-1]
        assert isinstance(envelope, ChatEnvelope)
        assert envelope.is_error is True
        assert envelope.terminal_reason == "error"


class TestSseMapping:
    def _lines(self, payloads: list[dict[str, object]]) -> AsyncIterator[str]:
        async def lines() -> AsyncIterator[str]:
            for payload in payloads:
                yield f"data: {json.dumps(payload)}"

        return lines()

    def test_text_tool_use_and_done(self) -> None:
        payloads: list[dict[str, object]] = [
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Read "},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "t9", "name": "search"},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"query": "x"}'},
            },
            {"type": "content_block_stop", "index": 1},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {"output_tokens": 3},
            },
        ]

        async def collect() -> list[object]:
            return [event async for event in stream_events(self._lines(payloads), lambda: False)]

        events = asyncio.run(collect())
        assert any(isinstance(event, StreamDelta) and event.text == "Read " for event in events)
        tool = next(event for event in events if isinstance(event, StreamToolUse))
        assert tool.arguments == {"query": "x"}
        done = events[-1]
        assert isinstance(done, TurnDone)
        assert done.stop_reason == "tool_use"
        assert done.usage == {"output_tokens": 3}
        assert done.assistant == [
            {"type": "text", "text": "Read "},
            {"type": "tool_use", "id": "t9", "name": "search", "input": {"query": "x"}},
        ]


class TestMessagesClientRequest:
    def test_request_carries_key_model_and_tools(self) -> None:
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["key"] = request.headers.get("x-api-key")
            seen["body"] = json.loads(request.content)
            body = (
                'data: {"type": "content_block_start", "index": 0, '
                '"content_block": {"type": "text", "text": ""}}\n'
                'data: {"type": "content_block_delta", "index": 0, '
                '"delta": {"type": "text_delta", "text": "Hi"}}\n'
                'data: {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}\n'
            )
            return httpx.Response(200, text=body)

        async def run() -> list[object]:
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            client = MessagesClient(
                api_key="sk-test",
                model="claude-test",
                system="be brief",
                tools=[{"name": "search", "input_schema": {"type": "object"}}],
                http=http,
            )
            await client.query("hello")
            events = [event async for event in client.receive_response()]
            await client.disconnect()
            return events

        events = asyncio.run(run())
        assert seen["key"] == "sk-test"
        body = seen["body"]
        assert isinstance(body, dict)
        assert body["model"] == "claude-test"
        assert body["messages"] == [{"role": "user", "content": "hello"}]
        assert body["tools"] == [{"name": "search", "input_schema": {"type": "object"}}]
        assert any(isinstance(event, StreamDelta) and event.text == "Hi" for event in events)
