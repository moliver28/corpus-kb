"""SYNC-07 merge-studies v1: the ``project_merge`` op's behavior pins.

DuckDB carries the full matrix (migrations run against tmp files, so the
tests stay hermetic); the Postgres twin lives in
``test_merge_studies_postgres.py``. Registry pins mirror the claim-op
tests: one catalogue row, one envelope, four surfaces.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from corpus_kb.contracts.catalogue_project import MERGE_ENVELOPE, PROJECT_OPERATIONS
from corpus_kb.errors import ProjectNotFoundError, ValidationError

TENANT = "00000000-0000-0000-0000-000000000001"
SOURCE_ID = "44444444-4444-4444-4444-555555555555"
TARGET_ID = "44444444-4444-4444-4444-666666666666"
DOC_A = "00000000-0000-0000-0000-00000000a001"
DOC_B = "00000000-0000-0000-0000-00000000b001"
DOC_C = "00000000-0000-0000-0000-00000000c001"
SHA_A = "a" * 64
SHA_B = "b" * 64
SOURCE_SLUG = "study-src"
TARGET_SLUG = "master-project"


async def _seed_merge_world(
    gw: Any,
    *,
    source_doc_b_sha: str | None = SHA_B,
    source_doc_c_sha: str | None = None,
    target_origin_sha: str | None = SHA_A,
) -> None:
    """Two projects; the target holds one origin document with SHA_A.

    The source study holds document B (hashed when ``source_doc_b_sha``
    is set) and document C (hashed when ``source_doc_c_sha`` is set, so
    the no-hash merge rule gets a live row).
    """
    for project_id, slug in ((SOURCE_ID, SOURCE_SLUG), (TARGET_ID, TARGET_SLUG)):
        await gw.execute(
            "INSERT INTO research_projects (project_id, tenant_id, name, slug)"
            " VALUES ($1, $2, $3, $4)",
            project_id,
            TENANT,
            slug,
            slug,
        )
    await gw.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id)"
        " VALUES ($1, $2, $3, 'text', $4)",
        DOC_A,
        TENANT,
        "merge-target-origin",
        TARGET_ID,
    )
    if target_origin_sha is not None:
        await gw.execute(
            "INSERT INTO document_content_sha (doc_id, tenant_id, content_sha) VALUES ($1, $2, $3)",
            DOC_A,
            TENANT,
            target_origin_sha,
        )
    for doc_id, source, sha in (
        (DOC_B, "merge-source-b", source_doc_b_sha),
        (DOC_C, "merge-source-c", source_doc_c_sha),
    ):
        await gw.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id)"
            " VALUES ($1, $2, $3, 'text', $4)",
            doc_id,
            TENANT,
            source,
            SOURCE_ID,
        )
        if sha is not None:
            await gw.execute(
                "INSERT INTO document_content_sha (doc_id, tenant_id, content_sha)"
                " VALUES ($1, $2, $3)",
                doc_id,
                TENANT,
                sha,
            )


@pytest.fixture()
async def merge_gw(tmp_path: Path) -> Any:
    pytest.importorskip("duckdb")
    from corpus_kb._setup.migrate import DUCKDB_DSN_PREFIX, run_duckdb_migrations
    from corpus_kb.storage.gateway import DuckDbGateway

    db_path = tmp_path / "merge.duckdb"
    dsn = f"{DUCKDB_DSN_PREFIX}{db_path.as_posix()}"
    run_duckdb_migrations(dsn)
    gw = await DuckDbGateway.connect(dsn)
    yield gw
    await gw.close()


def _op(name: str) -> Any:
    return next(op for op in PROJECT_OPERATIONS if op.name == name)


def test_merge_row_exists() -> None:
    op = _op("project_merge")
    assert op.envelope_keys == MERGE_ENVELOPE
    assert [param.name for param in op.params] == [
        "source_slug",
        "target_slug",
        "tenant_id",
    ]


def test_merge_surfaces_declare_all_four() -> None:
    op = _op("project_merge")
    assert {surface.kind for surface in op.surfaces} == {"mcp", "cli", "http", "socket"}


async def test_merge_claims_and_skips_duplicates(merge_gw: Any) -> None:
    from corpus_kb.tools.merge_tools import project_merge

    gw = merge_gw
    await _seed_merge_world(gw)
    out = await project_merge(gw, SOURCE_SLUG, TARGET_SLUG, tenant_id=TENANT)
    assert out["status"] == "success"
    assert out["source_project_id"] == SOURCE_ID
    assert out["target_project_id"] == TARGET_ID
    # Document B merges; document C carries no hash, so it merges too;
    # nothing duplicates because the target only holds SHA_A and no
    # source document carries it.
    assert out["merged"] == 2
    assert out["skipped_duplicates"] == 0
    assert out["already_claimed"] == 0
    assert [entry["doc_id"] for entry in out["entries"]] == [DOC_B, DOC_C]
    assert [entry["action"] for entry in out["entries"]] == ["merged", "merged"]


async def test_merge_skips_target_hash_and_is_idempotent(merge_gw: Any) -> None:
    from corpus_kb.tools.merge_tools import project_merge

    gw = merge_gw
    await _seed_merge_world(gw, source_doc_b_sha=SHA_A)
    out = await project_merge(gw, SOURCE_SLUG, TARGET_SLUG, tenant_id=TENANT)
    # Document B's hash is already in the target, so only C merges.
    assert out["merged"] == 1
    assert out["skipped_duplicates"] == 1
    assert out["entries"][0] == {"doc_id": DOC_B, "action": "duplicate"}
    again = await project_merge(gw, SOURCE_SLUG, TARGET_SLUG, tenant_id=TENANT)
    # The re-merge writes nothing: B is a duplicate, C is already claimed.
    assert again["merged"] == 0
    assert again["skipped_duplicates"] == 1
    assert again["already_claimed"] == 1
    assert again["entries"][0] == {"doc_id": DOC_B, "action": "duplicate"}
    assert again["entries"][1] == {"doc_id": DOC_C, "action": "already_claimed"}


async def test_merge_unknown_slug_raises_project_not_found(merge_gw: Any) -> None:
    from corpus_kb.tools.merge_tools import project_merge

    gw = merge_gw
    await _seed_merge_world(gw)
    with pytest.raises(ProjectNotFoundError):
        await project_merge(gw, "no-such-slug", TARGET_SLUG, tenant_id=TENANT)
    with pytest.raises(ProjectNotFoundError):
        await project_merge(gw, SOURCE_SLUG, "no-such-slug", tenant_id=TENANT)


async def test_merge_same_slug_raises_validation_error(merge_gw: Any) -> None:
    from corpus_kb.tools.merge_tools import project_merge

    gw = merge_gw
    with pytest.raises(ValidationError):
        await project_merge(gw, SOURCE_SLUG, SOURCE_SLUG, tenant_id=TENANT)


async def test_merge_empty_slug_raises_validation_error(merge_gw: Any) -> None:
    from corpus_kb.tools.merge_tools import project_merge

    gw = merge_gw
    with pytest.raises(ValidationError):
        await project_merge(gw, "", TARGET_SLUG, tenant_id=TENANT)


async def test_merge_writes_claim_rows(merge_gw: Any) -> None:
    from corpus_kb.tools.merge_tools import project_merge

    gw = merge_gw
    await _seed_merge_world(gw)
    await project_merge(gw, SOURCE_SLUG, TARGET_SLUG, tenant_id=TENANT)
    rows = await gw.fetch(
        "SELECT doc_id, source_project_id FROM project_claims"
        " WHERE tenant_id = $1 AND project_id = $2 ORDER BY doc_id",
        TENANT,
        TARGET_ID,
    )
    assert [(str(row["doc_id"]), str(row["source_project_id"])) for row in rows] == [
        (DOC_B, SOURCE_ID),
        (DOC_C, SOURCE_ID),
    ]
