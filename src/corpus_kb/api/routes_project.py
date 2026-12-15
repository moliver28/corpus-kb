"""Project-table op routes (Track C2).

Thin adapters, one per catalogue row: POST /api/project/{provision,
list, drop, claim, claim-list, merge}. Each route parses JSON, calls
the shared handler, and returns JSONResponse through ``@route_errors``
— ONE error path.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse

from corpus_kb.api._body import opt_str, parse_body, route_errors
from corpus_kb.contracts.model import DEFAULT_TENANT_ID as _TENANT_DEFAULT


async def _pool():
    from corpus_kb.api.research_http import research_pool

    return await research_pool()


@route_errors
async def project_provision_route(request: Request) -> JSONResponse:
    """POST /api/project/provision — create raw_<slug> + registry row."""
    from corpus_kb.tools.project_tools import project_provision

    body = await parse_body(request)
    result = await project_provision(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
        slug=opt_str(body.get("slug")) or "",
        project_id=opt_str(body.get("project_id")),
    )
    return JSONResponse(result)


@route_errors
async def project_list_route(request: Request) -> JSONResponse:
    """POST /api/project/list — the provisioned raw tables."""
    from corpus_kb.tools.project_tools import project_list

    body = await parse_body(request)
    result = await project_list(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
    )
    return JSONResponse(result)


@route_errors
async def project_drop_route(request: Request) -> JSONResponse:
    """POST /api/project/drop — drop one raw table + its registry row."""
    from corpus_kb.tools.project_tools import project_drop

    body = await parse_body(request)
    result = await project_drop(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
        slug=opt_str(body.get("slug")) or "",
    )
    return JSONResponse(result)


@route_errors
async def project_claim_route(request: Request) -> JSONResponse:
    """POST /api/project/claim — claim one stored document into a project."""
    from corpus_kb.tools.project_tools import project_claim

    body = await parse_body(request)
    result = await project_claim(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
        doc_id=opt_str(body.get("doc_id")) or "",
        slug=opt_str(body.get("slug")) or "",
        project_id=opt_str(body.get("project_id")),
    )
    return JSONResponse(result)


@route_errors
async def project_claim_list_route(request: Request) -> JSONResponse:
    """POST /api/project/claim-list — the claim rows, doc or project filtered."""
    from corpus_kb.tools.project_tools import project_claim_list

    body = await parse_body(request)
    result = await project_claim_list(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
        doc_id=opt_str(body.get("doc_id")),
        slug=opt_str(body.get("slug")),
    )
    return JSONResponse(result)


@route_errors
async def project_merge_route(request: Request) -> JSONResponse:
    """POST /api/project/merge — fold one study's claims into a project."""
    from corpus_kb.tools.merge_tools import project_merge

    body = await parse_body(request)
    result = await project_merge(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
        source_slug=opt_str(body.get("source_slug")) or "",
        target_slug=opt_str(body.get("target_slug")) or "",
    )
    return JSONResponse(result)


@route_errors
async def project_route_route(request: Request) -> JSONResponse:
    """POST /api/project/route — get or set the active project binding."""
    from corpus_kb.tools.route_tools import project_route

    body = await parse_body(request)
    result = await project_route(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
        slug=opt_str(body.get("slug")),
    )
    return JSONResponse(result)


@route_errors
async def project_reference_route(request: Request) -> JSONResponse:
    """POST /api/project/reference — the documents a project references."""
    from corpus_kb.tools.route_tools import project_reference

    body = await parse_body(request)
    result = await project_reference(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
        slug=opt_str(body.get("slug")) or "",
    )
    return JSONResponse(result)


@route_errors
async def dedup_retro_route(request: Request) -> JSONResponse:
    """POST /api/documents/dedup-retro — backfill hashes, report duplicates."""
    from corpus_kb.tools.route_tools import dedup_retro

    body = await parse_body(request)
    result = await dedup_retro(
        await _pool(),
        tenant_id=str(body.get("tenant_id", _TENANT_DEFAULT)),
        scope=opt_str(body.get("scope")),
    )
    return JSONResponse(result)
