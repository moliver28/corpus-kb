"""SQL query + embed routes (the search family moved to the manifest).

POST /api/query/sql, /api/embed

Latency pass Wave 3: the seven search-family routes (search, similar,
context, lexical pair, query, verify) derive from the manifest rows
(``corpus_kb.manifest``) and register through ``api/http.py``. These two
routes stay hand-written — different catalogue families (query-sql has
no catalogue row; embed is a meta utility), so the manifest does not
cover them yet.

Thin adapters: parse JSON, call the shared handler layer, return
JSONResponse. Every route runs through ``@route_errors`` (api._body) —
ONE error path. Handler imports stay inside the route bodies so tests can
monkeypatch the handler-module singletons.
"""

from __future__ import annotations

from uuid import UUID

from starlette.requests import Request
from starlette.responses import JSONResponse

from corpus_kb.api._body import opt_bool, parse_body, route_errors
from corpus_kb.contracts.model import DEFAULT_TENANT_ID
from corpus_kb.domain.models import SQLQuery
from corpus_kb.errors import ValidationError


@route_errors
async def query_sql(request: Request) -> JSONResponse:
    """POST /api/query/sql — execute a read-only SQL query."""
    from corpus_kb.handlers.query_handler import get_query_handler

    body = await parse_body(request)
    query = SQLQuery(
        tenant_id=UUID(body.get("tenant_id", DEFAULT_TENANT_ID)),
        sql=body["sql"],
        params=body.get("params", {}),
    )
    handler = get_query_handler()
    results = await handler.handle_sql_query(query)
    return JSONResponse({"status": "success", "result": results})


@route_errors
async def embed_text(request: Request) -> JSONResponse:
    """POST /api/embed — embed text with optional instruction prefix."""
    import asyncio

    from corpus_kb.handlers.coding_handler import load_instruct
    from corpus_kb.rag.embedder import OllamaEmbedder

    body = await parse_body(request)
    text = str(body.get("text", ""))
    requested_instructed = opt_bool(body.get("instructed"), False)

    if not text:
        raise ValidationError("text is required")

    instruct = load_instruct()
    payload = instruct(text) if (instruct is not None and requested_instructed) else text
    # Per-request embedder: single texts gain nothing from a shared cache,
    # and the blocking Ollama round trip runs off the event loop.
    vector = await asyncio.to_thread(OllamaEmbedder().embed, payload)
    return JSONResponse(
        {
            "vector": vector,
            "instructed": instruct is not None and requested_instructed,
            "dimensions": len(vector),
        }
    )
