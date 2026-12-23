"""The Anthropic Messages API transport for the ``anthropic-api`` rung.

One class owns the streamed HTTP conversation the API needs: user turns,
assistant content blocks (text + tool_use), and tool_result blocks. The
rung maps the yielded events to chat events; this module never touches
the corpus.

``httpx`` is a base dependency, so there is no extra install and no lazy
import. The API key travels in the ``x-api-key`` header only: it is
never logged and never stored on disk.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx

from corpus_kb.chat.anthropic_sse import StreamError, StreamEvent, TurnDone, stream_events
from corpus_kb.errors import DependencyMissingError

__all__ = [
    "ANTHROPIC_API_KEY_ENV",
    "ANTHROPIC_BASE_URL_ENV",
    "ANTHROPIC_MODEL_ENV",
    "DEFAULT_ANTHROPIC_MODEL",
    "MessagesClient",
    "api_key_or_error",
]

ANTHROPIC_API_KEY_ENV = "ANTHROPIC_API_KEY"
ANTHROPIC_BASE_URL_ENV = "ANTHROPIC_BASE_URL"
ANTHROPIC_MODEL_ENV = "ANTHROPIC_MODEL"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-5"
DEFAULT_BASE_URL = "https://api.anthropic.com"
_API_VERSION = "2023-06-01"
_MAX_TOKENS = 4096


def api_key_or_error(api_key: str | None) -> str:
    """The key, or a typed refusal naming the variable to set."""
    key = (api_key or "").strip()
    if not key:
        raise DependencyMissingError(
            f"{ANTHROPIC_API_KEY_ENV} is not set. Set it for the server. Then restart.",
            remediation=(
                f"Export {ANTHROPIC_API_KEY_ENV}, or set chat.backend to ollama. "
                "Then restart the server."
            ),
        )
    return key


class MessagesClient:
    """One conversation over ``POST /v1/messages`` (streamed).

    ``query`` appends the user turn, ``receive_response`` streams ONE API
    response, and ``send_tool_results`` appends the tool results before
    the next ``receive_response``. The conversation lives here because
    the API is stateless: every request replays the whole message list.
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        system: str,
        tools: list[dict[str, object]],
        base_url: str = DEFAULT_BASE_URL,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._system = system
        self._tools = tools
        self._base_url = base_url.rstrip("/")
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(120.0))
        self._messages: list[dict[str, object]] = []
        self._interrupted = False

    async def connect(self) -> None:
        """No handshake: the first request opens the connection."""
        return None

    async def query(self, prompt: str) -> None:
        """Append one user turn to the conversation."""
        self._messages.append({"role": "user", "content": prompt})

    async def send_tool_results(self, results: list[tuple[str, str, bool]]) -> None:
        """Append the tool_result blocks the model reads next."""
        self._messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_id,
                        "content": text,
                        **({"is_error": True} if is_error else {}),
                    }
                    for tool_id, text, is_error in results
                ],
            }
        )

    async def interrupt(self) -> None:
        """Stop the stream at the next line; the receipt still drains."""
        self._interrupted = True

    async def disconnect(self) -> None:
        """Close the HTTP client."""
        await self._http.aclose()

    async def receive_response(self) -> AsyncIterator[StreamEvent]:
        """Stream one API response as text, tool_use, and a done event."""
        self._interrupted = False
        payload: dict[str, object] = {
            "model": self._model,
            "max_tokens": _MAX_TOKENS,
            "system": self._system,
            "messages": self._messages,
            "stream": True,
        }
        if self._tools:
            payload["tools"] = self._tools
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": _API_VERSION,
            "content-type": "application/json",
        }
        try:
            async with self._http.stream(
                "POST", f"{self._base_url}/v1/messages", headers=headers, json=payload
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")
                    yield StreamError(
                        "The Anthropic API refused the request "
                        f"({response.status_code}): {body[:300]}"
                    )
                    return
                async for event in stream_events(response.aiter_lines(), lambda: self._interrupted):
                    if isinstance(event, TurnDone):
                        self._messages.append({"role": "assistant", "content": event.assistant})
                    yield event
        except httpx.HTTPError as exc:
            yield StreamError(f"The Anthropic API request failed: {exc}")
            yield TurnDone(stop_reason="error")
