"""SYNC-07 merge-studies v1: the Postgres twin for ``project_merge``.

One seeded merge proves the tenant-GUC/RLS path (every seed rides the
gateway transaction, the same rule the handler follows); the DuckDB
behavior matrix lives in ``test_merge_studies.py``. Skips when Postgres
is unreachable (the shared pg_pool fixture).
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

SHA_A = "a" * 64


async def test_merge_on_postgres_claims_and_skips(pg_pool: Any) -> None:
    """A target-held content hash skips its source document on Postgres."""
    from corpus_kb.storage.gateway import as_gateway
    from corpus_kb.tools.merge_tools import project_merge

    pool = pg_pool
    tenant = str(uuid4())
    source_id = str(uuid4())
    target_id = str(uuid4())
    doc_a = str(uuid4())
    doc_b = str(uuid4())
    gw: Any = as_gateway(pool)
    async with gw.transaction(tenant) as tx:
        for project_id, slug in ((source_id, "pg-study-src"), (target_id, "pg-master-project")):
            await tx.execute(
                "INSERT INTO research_projects (project_id, tenant_id, name, slug)"
                " VALUES ($1::uuid, $2::uuid, $3, $4)",
                project_id,
                tenant,
                slug,
                slug,
            )
        await tx.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id)"
            " VALUES ($1::uuid, $2::uuid, $3, 'text', $4::uuid)",
            doc_a,
            tenant,
            "pg-merge-target-origin",
            target_id,
        )
        await tx.execute(
            "INSERT INTO document_content_sha (doc_id, tenant_id, content_sha)"
            " VALUES ($1::uuid, $2::uuid, $3)",
            doc_a,
            tenant,
            SHA_A,
        )
        await tx.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, project_id)"
            " VALUES ($1::uuid, $2::uuid, $3, 'text', $4::uuid)",
            doc_b,
            tenant,
            "pg-merge-source-b",
            source_id,
        )
        await tx.execute(
            "INSERT INTO document_content_sha (doc_id, tenant_id, content_sha)"
            " VALUES ($1::uuid, $2::uuid, $3)",
            doc_b,
            tenant,
            SHA_A,
        )
    out = await project_merge(pool, "pg-study-src", "pg-master-project", tenant_id=tenant)
    assert out["merged"] == 0
    assert out["skipped_duplicates"] == 1
    assert out["entries"] == [{"doc_id": doc_b, "action": "duplicate"}]
