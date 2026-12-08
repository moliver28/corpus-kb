"""OpenAI-compatible /v1 adapter (UX program Wave 2) — Starlette routes.

Three routes so any OpenAI SDK client or chat frontend (Open WebUI,
LibreChat, Jan) can use corpus-kb as its RAG backend:

  POST /v1/chat/completions  JSON + SSE; the ask operation behind it
  POST /v1/embeddings        the config-wired embedder (no database needed)
  GET  /v1/models            the embedding and answer model names

Gated by ``server.openai_compat`` (default true): ``v1_routes()`` reads
the config at app-build time and returns an empty tuple when the flag is
off, so the routes are simply never registered (no 404 handler needed).

Documented protocol deviations from the OpenAI wire format (see also
``api/_v1_wire.py``, the wire plumbing this module builds on):
  * Errors use the OpenAI error object ``{"error": {"message", "type",
    "code"}}`` — NOT the house ``{status, error, error_type}`` envelope
    (api/_body.py). These routes therefore bypass ``@route_errors``.
  * ``usage`` is omitted everywhere: token counts are not tracked yet.
  * SSE streaming (issue #131): ``stream: true`` streams the grounded
    answer as ``chat.completion.chunk`` frames WHILE it generates (TTFT
    below total generation time), then the Sources block, then
    ``[DONE]``. A degraded envelope before the first content frame keeps
    the 503 retryable shape; a failure after content started emits the
    OpenAI mid-stream error frame and stops — never a fake completion.
  * A ``degraded`` ask envelope answers 503 only when it carries no
    answer. A degraded envelope WITH an extractive answer serves 200;
    the ``model`` field then carries the degraded note as the marker.
  * ``temperature`` is accepted but ignored: generation runs at
    temperature 0 (the ask operation's groundedness contract).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from corpus_kb.api._v1_wire import (
    SSE_MEDIA_TYPE,
    ChatCompletionRequest,
    EmbeddingsRequest,
    completion_content,
    json_body,
    last_user_query,
    openai_error,
    sse_body,
    validation_error,
)
from corpus_kb.config import load_config
from corpus_kb.errors import EmbedderUnavailable

# ---------------------------------------------------------------------------
# Route handlers (tool imports INSIDE the bodies — the house test seam)
# ---------------------------------------------------------------------------


async def chat_completions(request: Request) -> Response:
    """POST /v1/chat/completions — the ask operation in OpenAI clothing."""
    from corpus_kb.tools.ask_tools import ask as ask_tool

    data, error = await json_body(request)
    if error is not None:
        return error
    try:
        payload = ChatCompletionRequest.model_validate(data)
    except ValidationError as exc:
        return validation_error(exc)
    query = last_user_query(payload.messages)
    if not query:
        return openai_error(
            400,
            "messages must contain a user message with non-empty content",
            "invalid_request_error",
            None,
        )
    cfg = load_config()
    llm_section = cfg.get("llm")
    default_model = str(llm_section.get("model", "")) if isinstance(llm_section, dict) else ""
    model = payload.model or default_model
    if payload.stream:
        return await _chat_stream_response(query, cfg, model)
    try:
        envelope = await ask_tool(query, config=cfg)
    except Exception as exc:  # ask never raises by contract; belt and braces
        return openai_error(500, f"internal error: {exc}", "internal_error", "internal_error")
    if not isinstance(envelope, dict):
        return openai_error(
            500, "internal error: bad ask envelope", "internal_error", "internal_error"
        )
    result = envelope.get("result")
    if envelope.get("status") == "degraded":
        note = "generation unavailable"
        answer = ""
        if isinstance(result, dict):
            note = str(result.get("note", "") or note)
            answer = str(result.get("answer", "") or "")
        if not answer.strip():
            # Degraded with no usable answer keeps the retryable shape.
            # W9a-2: the 503 marshals the EmbedderUnavailable contract
            # (one class = one status); the note keeps the real cause.
            error = EmbedderUnavailable(note)
            return openai_error(
                error.http_status, str(error), "service_unavailable", "service_unavailable"
            )
        # Degraded WITH an extractive answer serves it; the model field
        # carries the degraded note as the honest marker (W3).
        content = completion_content(envelope)
        return JSONResponse(
            {
                "id": f"chatcmpl-{uuid4()}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": f"{model} (degraded: {note})",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
            }
        )
    content = completion_content(envelope)
    return JSONResponse(
        {
            "id": f"chatcmpl-{uuid4()}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
        }
    )


async def _chat_stream_response(query: str, cfg: dict[str, Any], model: str) -> Response:
    """``stream: true``: SSE over the ask operation's delta events.

    The route awaits the FIRST event so a degraded envelope before any
    content keeps the 503 retryable shape (the same byte-identical error
    response the non-streaming path returns). Anything else streams:
    content frames as grounded sentences complete, then the Sources
    block, then ``[DONE]`` (see ``_v1_wire.sse_body``).
    """
    from corpus_kb.ask.composer import STATUS_DEGRADED
    from corpus_kb.ask.streaming import AskStreamFinal
    from corpus_kb.tools.ask_tools import ask_stream as ask_stream_tool

    events = ask_stream_tool(query, config=cfg)
    try:
        first = await anext(events, None)
    except Exception as exc:  # ask_stream never raises by contract; belt and braces
        await events.aclose()
        return openai_error(500, f"internal error: {exc}", "internal_error", "internal_error")
    if first is None:
        await events.aclose()
        return openai_error(
            500, "internal error: bad ask stream", "internal_error", "internal_error"
        )
    if isinstance(first, AskStreamFinal) and first.bundle.status == STATUS_DEGRADED:
        await events.aclose()
        note = str(first.bundle.note or "generation unavailable")
        # W9a-2: the 503 marshals the EmbedderUnavailable contract; the
        # note keeps the real cause.
        error = EmbedderUnavailable(note)
        return openai_error(
            error.http_status, str(error), "service_unavailable", "service_unavailable"
        )
    return StreamingResponse(
        sse_body(events, first, model),
        media_type=SSE_MEDIA_TYPE,
        headers={"Cache-Control": "no-cache"},
    )


async def embeddings(request: Request) -> Response:
    """POST /v1/embeddings — the config-wired embedder, no pool required."""
    from corpus_kb.rag import PgmlEmbedder, create_embedder

    data, error = await json_body(request)
    if error is not None:
        return error
    try:
        payload = EmbeddingsRequest.model_validate(data)
    except ValidationError as exc:
        return validation_error(exc)
    texts = [payload.input] if isinstance(payload.input, str) else list(payload.input)
    if not texts:
        return openai_error(
            400, "input must contain at least one string", "invalid_request_error", None
        )
    cfg = load_config()
    try:
        embedder = create_embedder(cfg, None)
        if isinstance(embedder, PgmlEmbedder):
            vectors = await embedder.embed_batch(texts)
        else:
            # Blocking Ollama round trip stays off the event loop.
            vectors = await asyncio.to_thread(embedder.embed_batch, texts)
    except Exception as exc:
        return openai_error(500, f"internal error: {exc}", "internal_error", "internal_error")
    embedding_section = cfg.get("embedding")
    default_model = (
        str(embedding_section.get("model", "")) if isinstance(embedding_section, dict) else ""
    )
    return JSONResponse(
        {
            "object": "list",
            "data": [
                {"object": "embedding", "index": index, "embedding": vector}
                for index, vector in enumerate(vectors)
            ],
            "model": payload.model or default_model,
        }
    )


async def models(request: Request) -> Response:
    """GET /v1/models — the embedding model plus the answer model."""
    cfg = load_config()
    embedding_section = cfg.get("embedding")
    llm_section = cfg.get("llm")
    embedding_model = (
        str(embedding_section.get("model", "")) if isinstance(embedding_section, dict) else ""
    )
    llm_model = str(llm_section.get("model", "")) if isinstance(llm_section, dict) else ""
    return JSONResponse(
        {
            "object": "list",
            "data": [
                {"id": embedding_model, "object": "model"},
                {"id": llm_model, "object": "model"},
            ],
        }
    )


def v1_routes() -> tuple[Route, ...]:
    """The /v1 routes; empty when ``server.openai_compat`` is off."""
    cfg = load_config()
    server = cfg.get("server")
    if isinstance(server, dict) and not server.get("openai_compat", True):
        return ()
    return (
        Route("/v1/chat/completions", chat_completions, methods=["POST"]),
        Route("/v1/embeddings", embeddings, methods=["POST"]),
        Route("/v1/models", models, methods=["GET"]),
    )
