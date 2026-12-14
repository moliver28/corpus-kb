"""Search/query route family (zero-drift split of api/http.py).

POST /api/search, /api/search/similar, /api/search/context, /api/verify
POST /api/query, /api/query/sql, /api/embed

Thin adapters: parse JSON, call the shared handler layer, return
JSONResponse. Every route runs through ``@route_errors`` (api._body) —
ONE error path. Handler imports stay inside the route bodies so tests can
monkeypatch the handler-module singletons.
"""

from __future__ import annotations

from uuid import UUID

from starlette.requests import Request
from starlette.responses import JSONResponse

from corpus_kb.api._body import opt_bool, opt_int, parse_body, route_errors
from corpus_kb.contracts.model import DEFAULT_TENANT_ID
from corpus_kb.domain.models import (
    RoutedQuery,
    SearchContextQuery,
    SearchQuery,
    SQLQuery,
    VerifyAnswerQuery,
)
from corpus_kb.errors import ValidationError


@route_errors
async def search(request: Request) -> JSONResponse:
    """POST /api/search — hybrid vector + FTS search."""
    from corpus_kb.handlers.query_handler import get_query_handler
    from corpus_kb.handlers.query_integrity import envelope_to_payload

    body = await parse_body(request)
    query = SearchQuery(
        tenant_id=UUID(body.get("tenant_id", DEFAULT_TENANT_ID)),
        query=body["query"],
        # k=None keeps the handler contract: reranking.return_top_k decides.
        k=opt_int(body.get("k"), None, name="k"),
        source_type=body.get("source_type"),
        self_query=body.get("self_query"),
        scope=body.get("scope"),
    )
    handler = get_query_handler()
    envelope = await handler.handle_search_with_meta(query)
    # Additive honest envelope: legacy {status, result} consumers keep
    # working; degraded_excluded (+remedy on degraded_empty) is new.
    return JSONResponse(envelope_to_payload(envelope))


@route_errors
async def search_similar(request: Request) -> JSONResponse:
    """POST /api/search/similar — find chunks similar to a given chunk.

    Thin adapter (zero-drift law 1): the ONE tool layer
    (``tools.search_tools.search_similar``) owns the envelope, so the
    honest seed-vector abstain reaches every surface identically.
    """
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.tools.search_tools import search_similar as search_similar_tool

    body = await parse_body(request)
    result = await search_similar_tool(
        await research_pool(),
        body["chunk_id"],
        tenant_id=body.get("tenant_id", DEFAULT_TENANT_ID),
        k=opt_int(body.get("k"), 10, name="k"),
        scope=body.get("scope"),
    )
    return JSONResponse(result)


@route_errors
async def lexical_similar(request: Request) -> JSONResponse:
    """POST /api/search/lexical-similar — word-overlap neighbors, no vectors."""
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.tools.lexical_similar_tools import lexical_similar as tool

    body = await parse_body(request)
    result = await tool(
        await research_pool(),
        body["chunk_id"],
        tenant_id=body.get("tenant_id", DEFAULT_TENANT_ID),
        k=opt_int(body.get("k"), 10, name="k"),
    )
    return JSONResponse(result)


@route_errors
async def lexical_duplicates(request: Request) -> JSONResponse:
    """POST /api/search/lexical-duplicates — near-duplicate chunks, no vectors."""
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.tools.lexical_similar_tools import lexical_duplicates as tool

    body = await parse_body(request)
    result = await tool(
        await research_pool(),
        tenant_id=body.get("tenant_id", DEFAULT_TENANT_ID),
        k=opt_int(body.get("k"), 10, name="k"),
    )
    return JSONResponse(result)


@route_errors
async def search_context(request: Request) -> JSONResponse:
    """POST /api/search/context — search with surrounding context chunks.

    W8-3: the envelope (never the rows) carries the degraded record; the
    payload builder is the tool layer's ``context_payload`` (Law 1), so
    every surface serializes the declared key-set identically.
    """
    from corpus_kb.handlers.query_handler import get_query_handler
    from corpus_kb.tools.search_tools import context_payload

    body = await parse_body(request)
    query = SearchContextQuery(
        tenant_id=UUID(body.get("tenant_id", DEFAULT_TENANT_ID)),
        query=body["query"],
        k=opt_int(body.get("k"), 5, name="k"),
        context_chunks=opt_int(body.get("context_chunks"), 2, name="context_chunks"),
        scope=body.get("scope"),
    )
    handler = get_query_handler()
    envelope = await handler.handle_search_context_with_meta(query)
    return JSONResponse(context_payload(envelope))


@route_errors
async def verify(request: Request) -> JSONResponse:
    """POST /api/verify — claim-level groundedness verification against cited chunks."""
    from corpus_kb.handlers.query_handler import get_query_handler
    from corpus_kb.handlers.query_integrity import attach_trace_id
    from corpus_kb.utils.tracing import SPAN_VERIFY_ANSWER, span

    body = await parse_body(request)
    query = VerifyAnswerQuery(answer=body.get("answer", ""), chunk_ids=body.get("chunk_ids", []))
    # The span + shared trace attach (issue #296): the recorded envelope
    # matches the MCP leg's key-set exactly.
    with span(SPAN_VERIFY_ANSWER):
        result = await get_query_handler().handle_verify_answer(query)
        # exclude_none: the W10 handoff rides the dead-judge path only,
        # so the success and honest-abstain shapes stay byte-identical.
        return JSONResponse(
            attach_trace_id(
                {"status": "success", "result": result.model_dump(mode="json", exclude_none=True)}
            )
        )


@route_errors
async def route_query(request: Request) -> JSONResponse:
    """POST /api/query — adaptive routing across vector/SQL/graph backends."""
    from corpus_kb.handlers.query_integrity import attach_trace_id
    from corpus_kb.handlers.router_handler import get_router_handler
    from corpus_kb.utils.tracing import SPAN_ROUTE, span

    body = await parse_body(request)
    query = RoutedQuery(
        tenant_id=UUID(body.get("tenant_id", DEFAULT_TENANT_ID)),
        query=body["query"],
        k=opt_int(body.get("k"), None, name="k"),
    )
    # The span + shared trace attach (issue #296): the recorded envelope
    # matches the MCP leg's key-set exactly.
    with span(SPAN_ROUTE):
        handler = get_router_handler()
        result = await handler.handle_routed_query(query)
        return JSONResponse(
            attach_trace_id({"status": "success", "result": result.model_dump(mode="json")})
        )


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
