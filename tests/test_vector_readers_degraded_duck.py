"""Wave 7 reader tests on a live DuckDB (the DuckDB research legs).

The zero-literal guards must hold against the real engine: the COUNT
probes and the dense retrieval arms exclude zero-vector rows like NULL
rows, and the radar view answers a zero corpus with the empty path.
"""

from __future__ import annotations

from uuid import UUID

from _research_duckdb_seeds import (
    PROJECT,
    QUESTION,
    TENANT,
    probe,
    seed_ask_fixture,
    seed_radar_fixture,
)

from corpus_kb.research.notebook_views import (
    _CODABLE_COUNT_SQL_DUCK,
    uncoded_units,
)
from corpus_kb.research.retrieval import ResearchQuery
from corpus_kb.research.retrieval_duckdb import exchange_arms_duck, unit_arms_duck
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, vector_literal
from corpus_kb.storage.tenant_conn import tenant_connection

DIM = 1024


async def _migrated_gateway(tmp_path, name):
    from corpus_kb._setup.migrate import run_migrations
    from corpus_kb.research.fts_duckdb import ensure_research_fts

    path = tmp_path / name
    await run_migrations(duckdb_path_to_conn_string(str(path)))
    gateway = await DuckDbGateway.connect(duckdb_path_to_conn_string(str(path)))
    await ensure_research_fts(gateway)
    return gateway


def _dsn(tmp_path, name):
    return duckdb_path_to_conn_string(str(tmp_path / name))


# ---------------------------------------------------------------------------
# The COUNT probes (the missing-code radar inputs).
# ---------------------------------------------------------------------------


async def test_codable_count_guard_on_duckdb(tmp_path) -> None:
    gateway = await _migrated_gateway(tmp_path, "guards.duckdb")
    dsn = _dsn(tmp_path, "guards.duckdb")
    await seed_radar_fixture(dsn)
    async with tenant_connection(gateway, UUID(TENANT)) as conn:
        healthy = await conn.fetchval(_CODABLE_COUNT_SQL_DUCK, str(TENANT))
        assert int(healthy) == 4
    async with tenant_connection(gateway, UUID(TENANT)) as conn:
        await conn.execute("DELETE FROM research_assignments")
    async with tenant_connection(gateway, UUID(TENANT)) as conn:
        await conn.execute(
            "UPDATE research_units SET embedding = $1::FLOAT[1024]",
            vector_literal([0.0] * DIM),
        )
        zeroed = await conn.fetchval(_CODABLE_COUNT_SQL_DUCK, str(TENANT))
        assert int(zeroed) == 0


# ---------------------------------------------------------------------------
# The radar view path on a zero corpus.
# ---------------------------------------------------------------------------


async def test_radar_zero_corpus_paths_match_null_and_empty(tmp_path) -> None:
    gateway = await _migrated_gateway(tmp_path, "radar.duckdb")
    dsn = _dsn(tmp_path, "radar.duckdb")
    await seed_radar_fixture(dsn)
    tenant = UUID(TENANT)
    embedder = object()
    async with tenant_connection(gateway, tenant) as conn:
        await conn.execute(
            "UPDATE research_units SET embedding = $1::FLOAT[1024] WHERE seq >= 2",
            vector_literal([0.0] * DIM),
        )
    zero_uncoded = await uncoded_units(gateway, embedder, tenant)
    assert zero_uncoded["status"] == "empty"
    assert zero_uncoded["message"] == "no uncoded units"
    async with tenant_connection(gateway, tenant) as conn:
        await conn.execute("DELETE FROM research_units WHERE seq >= 2")
    null_uncoded = await uncoded_units(gateway, embedder, tenant)
    assert null_uncoded == zero_uncoded
    async with tenant_connection(gateway, tenant) as conn:
        await conn.execute("DELETE FROM research_assignments")
    async with tenant_connection(gateway, tenant) as conn:
        await conn.execute(
            "UPDATE research_units SET embedding = $1::FLOAT[1024]",
            vector_literal([0.0] * DIM),
        )
    zero_all = await uncoded_units(gateway, embedder, tenant)
    assert zero_all["status"] == "empty"
    assert "no gold prototypes" in zero_all["message"]
    async with tenant_connection(gateway, tenant) as conn:
        await conn.execute("DELETE FROM research_exchanges")
        await conn.execute("DELETE FROM research_units")
    bare_codebook = await uncoded_units(gateway, embedder, tenant)
    assert bare_codebook == zero_all


# ---------------------------------------------------------------------------
# The DuckDB dense arms against a real engine.
# ---------------------------------------------------------------------------


async def test_dense_arms_drop_zero_rows_on_duckdb(tmp_path) -> None:
    gateway = await _migrated_gateway(tmp_path, "arms.duckdb")
    dsn = _dsn(tmp_path, "arms.duckdb")
    await seed_ask_fixture(dsn)
    tenant = UUID(TENANT)
    project = UUID(PROJECT)
    q = ResearchQuery(query=QUESTION, tenant_id=tenant, project_id=project)
    probe_vec = probe(QUESTION)
    async with tenant_connection(gateway, tenant) as conn:
        unit_dense, _u_fts = await unit_arms_duck(conn, probe_vec, q, 10)
        assert len(unit_dense) == 2
        exchange_dense, _e_fts = await exchange_arms_duck(conn, probe_vec, q, 10)
        assert len(exchange_dense) == 2
        await conn.execute(
            "UPDATE research_units SET embedding = $1::FLOAT[1024] WHERE seq = 2",
            vector_literal([0.0] * DIM),
        )
        await conn.execute(
            "UPDATE research_exchanges SET embedding = $1::FLOAT[1024] WHERE seq = 2",
            vector_literal([0.0] * DIM),
        )
        unit_dense, _u_fts = await unit_arms_duck(conn, probe_vec, q, 10)
        exchange_dense, _e_fts = await exchange_arms_duck(conn, probe_vec, q, 10)
        assert len(unit_dense) == 1
        assert len(exchange_dense) == 1
        await conn.execute(
            "UPDATE research_units SET embedding = $1::FLOAT[1024]",
            vector_literal([0.0] * DIM),
        )
        await conn.execute(
            "UPDATE research_exchanges SET embedding = $1::FLOAT[1024]",
            vector_literal([0.0] * DIM),
        )
        unit_zero, _u_fts = await unit_arms_duck(conn, probe_vec, q, 10)
        exchange_zero, _e_fts = await exchange_arms_duck(conn, probe_vec, q, 10)
        assert unit_zero == []
        assert exchange_zero == []
