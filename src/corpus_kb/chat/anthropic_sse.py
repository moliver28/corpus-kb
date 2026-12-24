"""SSE mapping for the Anthropic Messages API stream.

The API sends named events whose ``data:`` payload carries the same
``type``. This module turns one response's lines into the small event
family the rung consumes: text pieces, complete tool_use blocks, errors,
and one final done event that also carries the assistant content the
conversation must replay.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

__all__ = [
    "StreamDelta",
    "StreamError",
    "StreamEvent",
    "StreamToolUse",
    "TurnDone",
    "stream_events",
]


@dataclass
class StreamDelta:
    """One text piece of the answer."""

    text: str


@dataclass
class StreamToolUse:
    """One complete tool_use block the model asked for."""

    tool_id: str
    name: str
    arguments: dict[str, object]


@dataclass
class StreamError:
    """One API or transport failure, already turned into plain text."""

    message: str


@dataclass
class TurnDone:
    """The end of one API response.

    ``assistant`` is the content to replay on the next request: the
    text that was streamed plus every tool_use block.
    """

    stop_reason: str
    usage: dict[str, object] = field(default_factory=dict)
    assistant: list[dict[str, object]] = field(default_factory=list)


StreamEvent = StreamDelta | StreamToolUse | StreamError | TurnDone


@dataclass
class _State:
    """The blocks and the stop record accumulated across one response."""

    blocks: dict[int, dict[str, object]] = field(default_factory=dict)
    partial_json: dict[int, str] = field(default_factory=dict)
    stop_reason: str = ""
    usage: dict[str, object] = field(default_factory=dict)


async def stream_events(
    lines: AsyncIterator[str], interrupted: Callable[[], bool]
) -> AsyncIterator[StreamEvent]:
    """Map one response's SSE lines onto the stream events.

    ``interrupted`` is polled after every event so a chat Stop breaks the
    read at the next line; the caller still gets the done event.
    """
    state = _State()
    async for line in lines:
        event = _parse_line(line)
        if event is None:
            continue
        for out in _event_events(event, state):
            yield out
        if interrupted():
            break
    yield TurnDone(
        stop_reason=state.stop_reason,
        usage=state.usage,
        assistant=_assistant_blocks(state.blocks),
    )


def _event_events(event: dict[str, object], state: _State) -> list[StreamEvent]:
    """The zero or more stream events one SSE payload produces."""
    kind = event.get("type")
    if kind == "content_block_start":
        _block_start(event, state)
    elif kind == "content_block_delta":
        return _block_delta(event, state)
    elif kind == "content_block_stop":
        return _block_stop(event, state)
    elif kind == "message_delta":
        _message_delta(event, state)
    elif kind == "error":
        return [_stream_error(event)]
    return []


def _block_start(event: dict[str, object], state: _State) -> None:
    block = event.get("content_block")
    if not isinstance(block, dict):
        return
    index = _index(event)
    state.blocks[index] = dict(block)
    if block.get("type") == "tool_use":
        state.partial_json[index] = ""


def _block_delta(event: dict[str, object], state: _State) -> list[StreamEvent]:
    delta = event.get("delta")
    if not isinstance(delta, dict):
        return []
    index = _index(event)
    if delta.get("type") == "text_delta":
        text = str(delta.get("text", ""))
        if not text:
            return []
        block = state.blocks.get(index)
        if block is not None:
            block["text"] = str(block.get("text", "")) + text
        return [StreamDelta(text)]
    if delta.get("type") == "input_json_delta":
        state.partial_json[index] = state.partial_json.get(index, "") + str(
            delta.get("partial_json", "")
        )
    return []


def _block_stop(event: dict[str, object], state: _State) -> list[StreamEvent]:
    index = _index(event)
    block = state.blocks.get(index)
    if block is None or block.get("type") != "tool_use":
        return []
    arguments = _json_object(state.partial_json.get(index, ""))
    block["input"] = arguments
    return [
        StreamToolUse(
            tool_id=str(block.get("id", "")),
            name=str(block.get("name", "")),
            arguments=arguments,
        )
    ]


def _message_delta(event: dict[str, object], state: _State) -> None:
    delta = event.get("delta")
    if isinstance(delta, dict) and delta.get("stop_reason"):
        state.stop_reason = str(delta["stop_reason"])
    usage = event.get("usage")
    if isinstance(usage, dict):
        state.usage.update(usage)


def _stream_error(event: dict[str, object]) -> StreamError:
    error = event.get("error")
    detail = error.get("message") if isinstance(error, dict) else None
    return StreamError(f"The Anthropic stream failed: {detail or 'unknown error'}")


def _index(event: dict[str, object]) -> int:
    """The content-block index, or 0 when absent or not a whole number."""
    raw = event.get("index")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _parse_line(line: str) -> dict[str, object] | None:
    """One SSE data payload, or None for comments and other lines."""
    if not line.startswith("data:"):
        return None
    raw = line[len("data:") :].strip()
    if not raw or raw == "[DONE]":
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _json_object(raw: str) -> dict[str, object]:
    """The tool input JSON, or an empty object when the model sent none."""
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _assistant_blocks(blocks: dict[int, dict[str, object]]) -> list[dict[str, object]]:
    """The assistant content to replay: text with words, tool_use always."""
    kept: list[dict[str, object]] = []
    for index in sorted(blocks):
        block = blocks[index]
        if block.get("type") == "text":
            text = str(block.get("text", ""))
            if text:
                kept.append({"type": "text", "text": text})
        elif block.get("type") == "tool_use":
            kept.append(
                {
                    "type": "tool_use",
                    "id": block.get("id", ""),
                    "name": block.get("name", ""),
                    "input": block.get("input", {}),
                }
            )
    return kept
