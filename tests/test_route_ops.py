"""GAP-01 rows 1-2: the route/reference/dedup-retro op behavior pins.

DuckDB carries the full matrix (migrations run against tmp files, so the
tests stay hermetic). Registry pins mirror the merge-op tests: one
catalogue row, one envelope, four surfaces each.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from corpus_kb.contracts.catalogue_dedup import DEDUP_OPERATIONS
from corpus_kb.contracts.catalogue_project import PROJECT_OPERATIONS
from corpus_kb.errors import ProjectNotFoundError, ValidationError

TENANT = "00000000-0000-0000-0000-000000000001"
PROJECT_ID = "44444444-4444-4444-4444-777777777777"
DOC_A = "00000000-0000-0000-0000-00000000e0a1"
DOC_B = "00000000-0000-0000-0000-00000000e0b1"
DOC_C = "00000000-0000-0000-0000-00000000e0c1"
CHUNK = "00000000-0000-0000-0000-00000001e001"
SLUG = "route-project"
SHA_C = "c" * 64


@pytest.fixture()
async def gw(tmp_path: Path) -> Any:
    pytest.importorskip("duckdb")
    from corpus_kb._setup.migrate import DUCKDB_DSN_PREFIX, run_duckdb_migrations
    from corpus_kb.storage.gateway import DuckDbGateway

    db_path = tmp_path / "route_ops.duckdb"
    dsn = f"{DUCKDB_DSN_PREFIX}{db_path.as_posix()}"
    run_duckdb_migrations(dsn)
    gateway = await DuckDbGateway.connect(dsn)
    yield gateway
    await gateway.close()


def _op(name: str) -> Any:
    rows = (*PROJECT_OPERATIONS, *DEDUP_OPERATIONS)
    return next(op for op in rows if op.name == _clean(name))


def _clean(name: str) -> str:
    return name


def test_registry_rows_declare_envelopes() -> None:
    route_op = _op("project_route")
    assert route_op.envelope_keys == (
        "status",
        "active_project_id",
        "active_project_slug",
        "changed",
    )
    assert {surface.kind for surface in route_op.surfaces} == {"mcp", "cli", "http", "socket"}
    ref_op = _op("project_reference")
    assert ref_op.envelope_keys == ("status", "entries", "count")
    dedup_op = _op("dedup_retro")
    assert dedup_op.envelope_keys == (
        "status",
        "scanned",
        "backfilled",
        "already_hashed",
        "skipped_no_text",
        "duplicate_groups",
        "duplicates",
    )


async def _seed_route_world(gw: Any, *, with_chunks: bool = True) -> None:
    await gw.execute(
        "INSERT INTO research_projects (project_id, tenant_id, name, slug) VALUES ($1, $2, $3, $4)",
        PROJECT_ID,
        TENANT,
        SLUG,
        SLUG,
    )
    for doc_id, source in ((DOC_A, "route-a"), (DOC_B, "route-b"), (DOC_C, "route-c")):
        await gw.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id)"
            " VALUES ($1, $2, $3, 'text', $4)",
            doc_id,
            TENANT,
            source,
            PROJECT_ID,
        )
    if not with_chunks:
        return
    for index, (doc_id, text) in enumerate(
        ((DOC_A, "same body"), (DOC_B, "same body"), (DOC_C, "own body"))
    ):
        await gw.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text, source_type)"
            " VALUES ($1, $2, $3, 0, $4, 'text')",
            f"{CHUNK[:-2]}{index:02d}",
            TENANT,
            doc_id,
            text,
        )


async def test_dedup_retro_backfills_and_reports(gw: Any) -> None:
    from corpus_kb.tools.route_tools import dedup_retro

    await _seed_route_world(gw)
    out = await dedup_retro(gw, scope=None, tenant_id=TENANT)
    assert out["status"] == "success"
    assert out["scanned"] == 3
    assert out["backfilled"] == 3
    assert out["already_hashed"] == 0
    assert out["skipped_no_text"] == 0
    assert out["duplicate_groups"] == 1
    group = out["duplicates"][0]
    assert group["count"] == 2
    assert group["doc_ids"] == [DOC_A, DOC_B]


async def test_dedup_retro_unknown_scope_slug(gw: Any) -> None:
    from corpus_kb.tools.route_tools import dedup_retro

    await _seed_route_world(gw, with_chunks=False)
    with pytest.raises(ProjectNotFoundError):
        await dedup_retro(gw, scope="no-such-project", tenant_id=TENANT)


async def test_dedup_retro_scope_limits_the_scan_to_one_project(gw: Any) -> None:
    from corpus_kb.tools.route_tools import dedup_retro

    await _seed_route_world(gw)
    await gw.execute(
        "INSERT INTO project_claims (tenant_id, project_id, doc_id) VALUES ($1, $2, $3)",
        TENANT,
        PROJECT_ID,
        DOC_A,
    )
    out = await dedup_retro(gw, scope=SLUG, tenant_id=TENANT)
    assert out["status"] == "success"
    assert out["scanned"] == 1
    assert out["backfilled"] == 1
    assert out["duplicate_groups"] == 0


async def test_dedup_retro_counts_textless_documents(gw: Any) -> None:
    from corpus_kb.tools.route_tools import dedup_retro

    await _seed_route_world(gw, with_chunks=False)
    out = await dedup_retro(gw, scope=None, tenant_id=TENANT)
    assert out["scanned"] == 3
    assert out["backfilled"] == 0
    assert out["skipped_no_text"] == 3
    assert out["duplicate_groups"] == 0


async def test_project_route_set_read_clear(gw: Any) -> None:
    from corpus_kb.tools.route_tools import project_route

    await _seed_route_world(gw, with_chunks=False)
    bound = await project_route(gw, slug=SLUG, tenant_id=TENANT)
    assert bound == {
        "status": "success",
        "active_project_id": PROJECT_ID,
        "active_project_slug": SLUG,
        "changed": True,
    }
    read = await project_route(gw, tenant_id=TENANT)
    assert read == {
        "status": "success",
        "active_project_id": PROJECT_ID,
        "active_project_slug": SLUG,
        "changed": False,
    }
    cleared = await project_route(gw, slug="", tenant_id=TENANT)
    assert cleared["active_project_id"] is None
    assert cleared["changed"] is True


async def test_project_route_unknown_slug(gw: Any) -> None:
    from corpus_kb.tools.route_tools import project_route

    with pytest.raises(ProjectNotFoundError):
        await project_route(gw, slug="no-such-project", tenant_id=TENANT)


async def test_project_reference_lists_claims(gw: Any) -> None:
    from corpus_kb.tools.route_tools import project_reference

    await _seed_route_world(gw, with_chunks=False)
    await gw.execute(
        "INSERT INTO project_claims (tenant_id, project_id, doc_id) VALUES ($1, $2, $3)",
        TENANT,
        PROJECT_ID,
        DOC_A,
    )
    out = await project_reference(gw, SLUG, tenant_id=TENANT)
    assert out["status"] == "success"
    assert out["count"] == 1
    entry = out["entries"][0]
    assert entry["doc_id"] == DOC_A
    assert entry["source"] == "route-a"


async def test_project_reference_requires_slug(gw: Any) -> None:
    from corpus_kb.tools.route_tools import project_reference

    with pytest.raises(ValidationError):
        await project_reference(gw, "  ", tenant_id=TENANT)
