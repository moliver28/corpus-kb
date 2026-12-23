"""Coding route family (zero-drift split of api/http.py).

POST /api/coding/embed-codebook, /api/coding/pool, /api/coding/code-batch
POST /api/coding/reliability, /api/coding/calibrate-floors, /api/coding/saturation

Thin adapters: parse JSON, call the shared coding handler, return
JSONResponse. Every route runs through ``@route_errors`` (api._body) —
ONE error path. Handler imports stay inside the route bodies so tests can
monkeypatch the handler-module singletons.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from corpus_kb.api._body import (
    opt_bool,
    opt_float,
    opt_int,
    opt_str,
    parse_body,
    route_errors,
)
from corpus_kb.api.routes_chunks import CHUNK_ROUTES
from corpus_kb.contracts.model import DEFAULT_TENANT_ID


@route_errors
async def coding_embed_codebook(request: Request) -> JSONResponse:
    """POST /api/coding/embed-codebook — Load codebook and embed each code."""
    from corpus_kb.handlers.coding_handler import get_coding_handler

    body = await parse_body(request)
    tenant_id = UUID(body.get("tenant_id", DEFAULT_TENANT_ID))
    codebook = body.get("codebook") or {}
    result = await get_coding_handler().handle_embed_codebook(tenant_id, codebook)
    return JSONResponse(result)


@route_errors
async def coding_pool(request: Request) -> JSONResponse:
    """POST /api/coding/pool — Run pooling (keyword + similarity)."""
    from corpus_kb.handlers.coding_handler import get_coding_handler

    body = await parse_body(request)
    tenant_id = UUID(body.get("tenant_id", DEFAULT_TENANT_ID))
    codebook_version_id = UUID(str(body["codebook_version_id"]))
    result = await get_coding_handler().handle_pool(tenant_id, codebook_version_id)
    return JSONResponse(result)


@route_errors
async def coding_code_batch(request: Request) -> JSONResponse:
    """POST /api/coding/code-batch — Run batch coding with routing."""
    from corpus_kb.coding.confidence_routing import Bands
    from corpus_kb.handlers.coding_handler import get_coding_handler

    body = await parse_body(request)
    tenant_id = UUID(body.get("tenant_id", DEFAULT_TENANT_ID))
    raw_bands = body.get("bands")
    bands = Bands(**raw_bands) if raw_bands else None
    result = await get_coding_handler().handle_code_batch(
        tenant_id,
        list(body.get("cells", [])),
        coder=body.get("coder"),
        model=body.get("model"),
        batch_id=body.get("batch_id"),
        coding_pass=opt_int(body.get("coding_pass"), 1, name="coding_pass"),
        bands=bands,
    )
    return JSONResponse(result)


@route_errors
async def coding_reliability(request: Request) -> JSONResponse:
    """POST /api/coding/reliability — Compute reliability (alpha/kappa)."""
    from corpus_kb.handlers.coding_handler import get_coding_handler

    body = await parse_body(request)
    tenant_id = UUID(body.get("tenant_id", DEFAULT_TENANT_ID))
    result = await get_coding_handler().handle_reliability(
        tenant_id,
        per_code_min=opt_int(body.get("per_code_min"), 5, name="per_code_min"),
        # Seeds are any-int (random.Random takes negatives); only the
        # database int8 bind range is refused.
        seed=opt_int(body.get("seed"), 17, name="seed", allow_negative=True),
        code_universe=body.get("code_universe"),
    )
    return JSONResponse(result)


@route_errors
async def coding_calibrate_floors(request: Request) -> JSONResponse:
    """POST /api/coding/calibrate-floors — Calibrate one code's pool/residual floor."""
    from corpus_kb.handlers.coding_handler import get_coding_handler

    body = await parse_body(request)
    tenant_id = UUID(body.get("tenant_id", DEFAULT_TENANT_ID))
    result = await get_coding_handler().handle_calibrate_floors(
        tenant_id,
        code_id=str(body["code_id"]),
        codebook_version_id=UUID(str(body["codebook_version_id"])),
        positive_chunk_ids=[UUID(str(c)) for c in body.get("positive_chunk_ids", [])],
        negative_chunk_ids=[UUID(str(c)) for c in body.get("negative_chunk_ids", [])],
        min_pos=opt_int(body.get("min_pos"), 10, name="min_pos"),
        global_fallback=body.get("global_fallback"),
    )
    return JSONResponse(result)


@route_errors
async def coding_saturation(request: Request) -> JSONResponse:
    """POST /api/coding/saturation — ISR + stop-rule saturation signal."""
    from corpus_kb.handlers.coding_handler import get_coding_handler

    body = await parse_body(request)
    tenant_id = UUID(body.get("tenant_id", DEFAULT_TENANT_ID))
    result = await get_coding_handler().handle_saturation(
        tenant_id,
        batch_id=body.get("batch_id"),
        threshold=opt_float(body.get("threshold"), 0.05, name="threshold"),
        min_samples=opt_int(body.get("min_samples"), 50, name="min_samples"),
    )
    return JSONResponse(result)


@route_errors
async def coding_prompt_test(request: Request) -> JSONResponse:
    """POST /api/coding/prompt-test — render, run the coder, summarize."""
    from corpus_kb.tools.prompt_test_tools import coding_prompt_test

    body = await parse_body(request)
    result = await coding_prompt_test(
        await _pool(),
        codes=list(body.get("codes", [])),
        tenant_id=str(body.get("tenant_id", DEFAULT_TENANT_ID)),
        template=opt_str(body.get("template")),
        unit_ids=body.get("unit_ids"),
        sample_n=opt_int(body.get("sample_n"), 5, name="sample_n"),
        reliability=opt_bool(body.get("reliability"), False),
        ledger=opt_str(body.get("ledger")),
        remainder_accepted=opt_int(body.get("remainder_accepted"), 0, name="remainder_accepted"),
        remainder_total=opt_int(body.get("remainder_total"), 0, name="remainder_total"),
    )
    return JSONResponse(result)


@route_errors
async def coding_prompt_render_route(request: Request) -> JSONResponse:
    """POST /api/coding/prompt-render — render one registry prompt."""
    from corpus_kb.tools.coding_tools import prompt_render

    body = await parse_body(request)
    result = await prompt_render(
        await _pool(),
        str(body["prompt_id"]),
        variables=body.get("variables"),
        tenant_id=str(body.get("tenant_id", DEFAULT_TENANT_ID)),
    )
    return JSONResponse(result)


# -- Issue #350 reads: thin adapters over the ONE shared tool functions
#    (the statements-routes shape), so MCP/socket/CLI answer the same
#    envelope the HTTP surface does. -------------------------------


async def _pool() -> Any:
    from corpus_kb.api.research_http import research_pool

    return await research_pool()


@route_errors
async def coding_status_route(request: Request) -> JSONResponse:
    """GET /api/coding/status — counts, saturation ratio, coverage, routes."""
    from corpus_kb.tools.coding_tools import coding_status

    tenant_id = request.query_params.get("tenant_id", DEFAULT_TENANT_ID)
    result = await coding_status(await _pool(), tenant_id=tenant_id)
    return JSONResponse(result)


@route_errors
async def coding_export_route(request: Request) -> JSONResponse:
    """POST /api/coding/export — accepted codes with chunk text, as rows."""
    from corpus_kb.tools.coding_tools import coding_export

    body = await parse_body(request)
    result = await coding_export(
        await _pool(),
        tenant_id=str(body.get("tenant_id", DEFAULT_TENANT_ID)),
        limit=opt_int(body.get("limit"), 1000, name="limit"),
        offset=opt_int(body.get("offset"), 0, name="offset"),
    )
    return JSONResponse(result)


#: The coding family's routes, registered by api.http (the family owns
#: its declarations; the app module spreads this tuple in). Declared
#: after the route functions, which it references by name.
CODING_ROUTES: tuple[Route, ...] = (
    Route("/api/coding/embed-codebook", coding_embed_codebook, methods=["POST"]),
    Route("/api/coding/pool", coding_pool, methods=["POST"]),
    Route("/api/coding/code-batch", coding_code_batch, methods=["POST"]),
    Route("/api/coding/reliability", coding_reliability, methods=["POST"]),
    Route("/api/coding/calibrate-floors", coding_calibrate_floors, methods=["POST"]),
    Route("/api/coding/saturation", coding_saturation, methods=["POST"]),
    Route("/api/coding/prompt-test", coding_prompt_test, methods=["POST"]),
    Route("/api/coding/status", coding_status_route, methods=["GET"]),
    Route("/api/coding/export", coding_export_route, methods=["POST"]),
    Route("/api/coding/prompt-render", coding_prompt_render_route, methods=["POST"]),
    # The chunks family rides this spread: http.py is at its size ceiling.
    *CHUNK_ROUTES,
)
