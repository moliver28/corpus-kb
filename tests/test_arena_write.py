"""The arena write side: mapped delta writes, catch-up, compaction (Wave 1c).

HERMETIC: a tmp .duckdb file with the full migration mirror; no Ollama
and no Postgres. The write path never touches an embedder.

Pins:
* a vector write lands in the delta and search sees it before any
  re-derive, at score parity with the SQL arm;
* absorb is idempotent (equal content skips, new content replaces);
* the sink lands rows before the table write and never fails the table;
* catch-up extends the delta from ``chunks_vectors`` after a restart
  (inserts, re-embeds, deletes) and compacts past the 10 percent rule;
* compaction is idempotent: byte-identical matrices and equal results;
* restart state lives in the files alone (the meta is the only trust);
* the same write sequence produces the same delta bytes (D1-D10).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
import pytest

from corpus_kb.kernels.arena_catchup import catch_up_delta, compact_arena, delta_matches
from corpus_kb.kernels.arena_delta import (
    DELTA_F32,
    DELTA_META,
    GROW_ROWS,
    read_delta_meta,
)
from corpus_kb.kernels.arena_derive import FRESHNESS_SQL, derive_arena
from corpus_kb.kernels.arena_files import arena_root, epoch_files, read_pointer, tenant_dir
from corpus_kb.kernels.arena_search import arena_top_k, forget_arena
from corpus_kb.kernels.arena_writers import forget_all_writers, writer_for, writer_fresh
from corpus_kb.projections.embed_rows import insert_chunk_vectors
from corpus_kb.projections.ids import deterministic_chunk_id
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, vector_literal

pytest.importorskip("duckdb")

TENANT1 = "a0000000-0000-0000-0000-000000000001"
DOC1 = "d0000000-0000-0000-0000-000000000001"
MODEL = "stub-model"
DIMS = 2560
ROWS = 40


@pytest.fixture(autouse=True)
def _clean_kernel_state():
    """Every test starts and ends with empty kernel registries."""
    forget_all_writers()
    yield
    forget_all_writers()


def _probe(conn: Any, tenant: str, model: str) -> tuple[int, str | None]:
    row = conn.execute(FRESHNESS_SQL, [tenant, model]).fetchone()
    return int(row[0]), (row[1].isoformat() if row[1] is not None else None)


def _sql_top(conn: Any, tenant: str, vector: np.ndarray, k: int = 10) -> list[str]:
    """The SQL arm's exact top-k on the shared connection (no second file
    connection: DuckDB refuses a differently configured one)."""
    norm = float(np.linalg.norm(vector)) or 1.0
    literal = vector_literal((vector / norm).tolist())
    rows = conn.execute(
        "SELECT cv.chunk_id FROM chunks_vectors cv"
        " JOIN chunks c ON cv.chunk_id = c.chunk_id"
        " JOIN documents d ON c.doc_id = d.doc_id"
        " WHERE cv.tenant_id = ? AND NOT cv.degraded"
        " AND c.tombstoned_at IS NULL AND c.superseded_at IS NULL"
        " ORDER BY (1 - array_cosine_distance(cv.embedding, CAST(? AS FLOAT[2560])))"
        " DESC, cv.chunk_id LIMIT ?",
        [tenant, literal, k],
    ).fetchall()
    return [str(row[0]) for row in rows]


def _add_table_row(raw: Any, chunk_id: str, vector: np.ndarray, index: int) -> None:
    """One usable chunk + vector row in the table (no sink involvement)."""
    raw.execute(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
        " VALUES (?, ?, ?, ?, ?)",
        [chunk_id, TENANT1, DOC1, index, f"row {chunk_id}"],
    )
    raw.execute(
        "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
        " degraded) VALUES (?, ?, ?, CAST(? AS FLOAT[2560]), FALSE)",
        [chunk_id, TENANT1, MODEL, vector_literal(vector.tolist())],
    )


def _derived_id(batch_start: int) -> str:
    """The chunk id ``insert_chunk_vectors`` derives for one batch slot."""
    return str(deterministic_chunk_id(UUID(DOC1), batch_start))


@pytest.fixture
async def write_gw(tmp_path: Path):
    """Migrated DuckDB gateway over a seeded 40x2560 matrix, plus files."""
    from corpus_kb._setup.migrate import run_duckdb_migrations

    rng = np.random.default_rng(11)
    matrix = rng.standard_normal((ROWS, DIMS)).astype(np.float32)
    db = tmp_path / "arena.duckdb"
    run_duckdb_migrations(duckdb_path_to_conn_string(str(db)))
    gateway = await DuckDbGateway.connect(str(db))
    raw = gateway._conn
    raw.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        [DOC1, TENANT1, "seed.md", "text", "hash-1"],
    )
    for i in range(ROWS):
        chunk_id = f"c{i:04d}"
        raw.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, ?, ?)",
            [chunk_id, TENANT1, DOC1, i, f"alpha text {i}"],
        )
        raw.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES (?, ?, ?, CAST(? AS FLOAT[2560]), ?)",
            [chunk_id, TENANT1, MODEL, vector_literal(matrix[i].tolist()), False],
        )
    yield raw, gateway, matrix, db
    forget_arena(db.parent / "arena", TENANT1)
    forget_all_writers()
    await gateway.close()


async def test_absorb_appends_and_search_sees_it(write_gw) -> None:
    raw, _gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    writer = writer_for(root, TENANT1, read_pointer(root, TENANT1))
    fresh = np.random.default_rng(3).standard_normal(DIMS).astype(np.float32)
    assert writer.absorb("n0001", fresh) == "appended"
    writer.commit()
    hits = arena_top_k(root, TENANT1, MODEL, (fresh / np.linalg.norm(fresh)).tolist(), 1)
    assert hits is not None and hits[0][0] == "n0001"
    assert abs(hits[0][1] - 1.0) < 1e-5
    assert writer.rows == 1


async def test_absorb_is_idempotent_and_replaces_new_content(write_gw) -> None:
    raw, _gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    writer = writer_for(root, TENANT1, read_pointer(root, TENANT1))
    first = np.random.default_rng(4).standard_normal(DIMS).astype(np.float32)
    second = np.random.default_rng(5).standard_normal(DIMS).astype(np.float32)
    assert writer.absorb("n0001", first) == "appended"
    assert writer.absorb("n0001", first) == "skipped"
    assert writer.rows == 1
    assert writer.absorb("n0001", second) == "appended"
    assert writer.rows == 2
    assert writer.tombstone_count() == 1
    writer.commit()
    hits = arena_top_k(root, TENANT1, MODEL, (second / np.linalg.norm(second)).tolist(), 1)
    assert hits is not None and hits[0][0] == "n0001"
    assert abs(hits[0][1] - 1.0) < 1e-5


def test_writer_rejects_mismatched_dims_and_stride(tmp_path: Path) -> None:
    writer = writer_fresh(tmp_path, "t-plain", MODEL, 8, id_stride=8)
    assert writer.absorb("x1", np.ones(16, dtype=np.float32)) == "rejected"
    long_id = "a-very-long-chunk-identifier"
    assert writer.absorb(long_id, np.ones(8, dtype=np.float32)) == "rejected"
    assert writer.rows == 0


def test_capacity_growth_keeps_every_row(tmp_path: Path) -> None:
    writer = writer_fresh(tmp_path, "t-grow", MODEL, 8, id_stride=8)
    rng = np.random.default_rng(6)
    count = GROW_ROWS + 10
    for i in range(count):
        vector = rng.standard_normal(8).astype(np.float32)
        assert writer.absorb(f"s{i:05d}", vector) == "appended"
    writer.commit()
    assert writer.rows == count
    meta = read_delta_meta(tmp_path / "t-grow")
    assert meta is not None and meta.rows == count and meta.capacity >= count


def test_tombstone_hides_base_and_delta_rows(write_gw) -> None:
    raw, _gateway, matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    writer = writer_for(root, TENANT1, read_pointer(root, TENANT1))
    assert writer.tombstone(["c0001", "c0002", "missing"]) == 2
    writer.commit()
    query = (matrix[1] / np.linalg.norm(matrix[1])).tolist()
    hits = arena_top_k(root, TENANT1, MODEL, query, ROWS)
    assert hits is not None
    hidden = [chunk_id for chunk_id, _ in hits]
    assert "c0001" not in hidden and "c0002" not in hidden


async def test_sink_lands_rows_and_table_keeps_parity(write_gw) -> None:
    raw, gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    fresh = np.random.default_rng(8).standard_normal(DIMS).astype(np.float32)
    chunk_id = _derived_id(90)
    _add_table_row(raw, chunk_id, fresh, 90)
    await insert_chunk_vectors(
        gateway,
        UUID(TENANT1),
        UUID(DOC1),
        90,
        [fresh.tolist()],
        MODEL,
        "$3::FLOAT[2560]",
        lambda vector: vector_literal(vector),
    )
    hits = arena_top_k(root, TENANT1, MODEL, (fresh / np.linalg.norm(fresh)).tolist(), 1)
    assert hits is not None and hits[0][0] == chunk_id, "the sink lands before the table"
    probe_total, probe_watermark = _probe(raw, TENANT1, MODEL)
    report = catch_up_delta(raw, root, TENANT1, MODEL, probe_total, probe_watermark)
    assert (report.appended, report.skipped, report.needs_compact) == (0, 1, False), (
        "the catch-up only verifies what the sink already landed"
    )
    assert _sql_top(raw, TENANT1, fresh, 1) == [chunk_id]


async def test_degraded_vectors_stay_out_of_the_delta(write_gw) -> None:
    raw, gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    fresh = np.random.default_rng(9).standard_normal(DIMS).astype(np.float32)
    zero = [0.0] * DIMS
    # Both slots need chunks rows (the FK spans degraded vector rows too).
    _add_table_row(raw, _derived_id(91), fresh, 91)
    raw.execute(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
        " VALUES (?, ?, ?, ?, ?)",
        [_derived_id(92), TENANT1, DOC1, 92, "degraded slot"],
    )
    await insert_chunk_vectors(
        gateway,
        UUID(TENANT1),
        UUID(DOC1),
        91,
        [fresh.tolist(), zero],
        MODEL,
        "$3::FLOAT[2560]",
        lambda vector: vector_literal(vector),
    )
    meta = read_delta_meta(root / TENANT1)
    assert meta is not None and meta.rows == 1, "only the usable vector lands"


async def test_sink_failure_never_fails_the_table(write_gw) -> None:
    raw, gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    # A delta file that cannot open (a directory in its place) must cost
    # freshness only: the sink swallows the error, the table write lands.
    delta_f32 = root / TENANT1 / DELTA_F32
    delta_f32.unlink(missing_ok=True)
    delta_f32.mkdir()
    (root / TENANT1 / DELTA_META).unlink(missing_ok=True)
    fresh = np.random.default_rng(10).standard_normal(DIMS).astype(np.float32)
    _add_table_row(raw, _derived_id(90), fresh, 90)
    await insert_chunk_vectors(
        gateway,
        UUID(TENANT1),
        UUID(DOC1),
        90,
        [fresh.tolist()],
        MODEL,
        "$3::FLOAT[2560]",
        lambda vector: vector_literal(vector),
    )
    probe_total, _watermark = _probe(raw, TENANT1, MODEL)
    assert probe_total == ROWS + 1, "the table write went through"
    report = catch_up_delta(raw, root, TENANT1, MODEL, probe_total, None)
    assert report.needs_compact, "an unwritable delta falls back to the re-derive"


async def test_catchup_appends_what_the_table_gained(write_gw) -> None:
    raw, _gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    fresh = np.random.default_rng(12).standard_normal(DIMS).astype(np.float32)
    _add_table_row(raw, "n3001", fresh, 91)
    probe_total, probe_watermark = _probe(raw, TENANT1, MODEL)
    report = catch_up_delta(raw, root, TENANT1, MODEL, probe_total, probe_watermark)
    assert report.appended == 1 and not report.needs_compact
    query = (fresh / np.linalg.norm(fresh)).tolist()
    hits = arena_top_k(root, TENANT1, MODEL, query, 1)
    assert hits is not None and hits[0][0] == "n3001"
    assert _sql_top(raw, TENANT1, fresh, 1) == ["n3001"]


async def test_catchup_is_idempotent_on_a_second_pass(write_gw) -> None:
    raw, _gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    fresh = np.random.default_rng(13).standard_normal(DIMS).astype(np.float32)
    _add_table_row(raw, "n3002", fresh, 92)
    probe_total, probe_watermark = _probe(raw, TENANT1, MODEL)
    first = catch_up_delta(raw, root, TENANT1, MODEL, probe_total, probe_watermark)
    delta_after_first = (root / TENANT1 / DELTA_F32).read_bytes()
    second = catch_up_delta(raw, root, TENANT1, MODEL, probe_total, probe_watermark)
    assert first.appended == 1
    assert second.appended == 0 and not second.needs_compact
    assert (root / TENANT1 / DELTA_F32).read_bytes() == delta_after_first


async def test_catchup_tombstones_table_deletes(write_gw) -> None:
    raw, _gateway, matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    raw.execute("UPDATE chunks SET tombstoned_at = NOW() WHERE chunk_id = 'c0007'")
    probe_total, probe_watermark = _probe(raw, TENANT1, MODEL)
    assert probe_total == ROWS - 1
    report = catch_up_delta(raw, root, TENANT1, MODEL, probe_total, probe_watermark)
    assert report.tombstoned == 1
    query = (matrix[7] / np.linalg.norm(matrix[7])).tolist()
    hits = arena_top_k(root, TENANT1, MODEL, query, ROWS)
    assert hits is not None and "c0007" not in [chunk_id for chunk_id, _ in hits]


async def test_catchup_compacts_past_the_tombstone_ratio(write_gw) -> None:
    raw, _gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    for i in range(6):
        raw.execute(
            "UPDATE chunks SET tombstoned_at = NOW() WHERE chunk_id = ?",
            [f"c{i:04d}"],
        )
    probe_total, probe_watermark = _probe(raw, TENANT1, MODEL)
    report = catch_up_delta(raw, root, TENANT1, MODEL, probe_total, probe_watermark)
    assert report.needs_compact and report.reason is not None
    derive_report = compact_arena(raw, root, TENANT1, MODEL)
    assert derive_report.rows == ROWS - 6
    assert read_delta_meta(root / TENANT1) is None, "the delta resets after compaction"


async def test_catchup_compacts_on_a_model_switch(write_gw) -> None:
    raw, _gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    probe_total, probe_watermark = _probe(raw, TENANT1, MODEL)
    report = catch_up_delta(raw, root, TENANT1, "other-model", probe_total, probe_watermark)
    assert report.needs_compact


async def test_compact_twice_is_byte_identical_and_equal(write_gw) -> None:
    raw, _gateway, matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    query = (matrix[5] / np.linalg.norm(matrix[5])).tolist()
    one = compact_arena(raw, root, TENANT1, MODEL)
    f32_one = epoch_files(root / TENANT1, one.epoch)[0].read_bytes()
    hits_one = arena_top_k(root, TENANT1, MODEL, query, 10)
    two = compact_arena(raw, root, TENANT1, MODEL)
    f32_two = epoch_files(root / TENANT1, two.epoch)[0].read_bytes()
    hits_two = arena_top_k(root, TENANT1, MODEL, query, 10)
    assert f32_one == f32_two, "the compact step is idempotent in content"
    assert hits_one == hits_two


async def test_restart_state_lives_in_the_files(write_gw) -> None:
    raw, _gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    fresh = np.random.default_rng(14).standard_normal(DIMS).astype(np.float32)
    _add_table_row(raw, "n4001", fresh, 92)
    writer = writer_for(root, TENANT1, read_pointer(root, TENANT1))
    writer.absorb("n4001", fresh)
    writer.commit()
    meta_before = read_delta_meta(root / TENANT1)
    forget_all_writers()
    forget_arena(root, TENANT1)
    assert read_delta_meta(root / TENANT1) == meta_before, "the meta file is the state"
    hits = arena_top_k(root, TENANT1, MODEL, (fresh / np.linalg.norm(fresh)).tolist(), 1)
    assert hits is not None and hits[0][0] == "n4001"
    fresh2 = np.random.default_rng(15).standard_normal(DIMS).astype(np.float32)
    _add_table_row(raw, "n4002", fresh2, 93)
    probe_total, probe_watermark = _probe(raw, TENANT1, MODEL)
    report = catch_up_delta(raw, root, TENANT1, MODEL, probe_total, probe_watermark)
    assert report.appended == 1
    hits2 = arena_top_k(root, TENANT1, MODEL, (fresh2 / np.linalg.norm(fresh2)).tolist(), 1)
    assert hits2 is not None and hits2[0][0] == "n4002"


def test_same_write_sequence_same_delta_bytes(tmp_path: Path) -> None:
    import json

    artifacts = []
    for name in ("t-one", "t-two"):
        root = tmp_path / name
        writer = writer_fresh(root, name, MODEL, 16, id_stride=8)
        rng = np.random.default_rng(16)
        for i in range(20):
            vector = rng.standard_normal(16).astype(np.float32)
            writer.absorb(f"d{i:03d}", vector)
        writer.absorb("d003", np.zeros(16, dtype=np.float32))
        writer.commit()
        directory = tenant_dir(root, name)
        meta = json.loads((directory / DELTA_META).read_text(encoding="utf-8"))
        del meta["tenant_id"]
        artifacts.append(((directory / DELTA_F32).read_bytes(), meta))
    assert artifacts[0] == artifacts[1]


async def test_delta_matches_tracks_the_verified_pair(write_gw) -> None:
    raw, _gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(raw, root, TENANT1, MODEL)
    probe_total, probe_watermark = _probe(raw, TENANT1, MODEL)
    assert delta_matches(root, TENANT1, probe_total, probe_watermark), (
        "no delta at all matches the Wave 1 shape"
    )
    writer = writer_for(root, TENANT1, read_pointer(root, TENANT1))
    vector = np.random.default_rng(17).standard_normal(DIMS).astype(np.float32)
    writer.absorb("n5001", vector)
    writer.commit()
    assert not delta_matches(root, TENANT1, probe_total, probe_watermark), (
        "an unverified delta row means the arena is behind"
    )


async def test_arm_serves_sink_rows_with_sql_envelope(write_gw) -> None:
    from corpus_kb.handlers import query_arena_arm
    from corpus_kb.handlers.query_arena_arm import maybe_arena_backend
    from tests.test_arena_kernel import ModelStubEmbedder

    raw, gateway, matrix, _db = write_gw
    embedder = ModelStubEmbedder(matrix)
    arena = maybe_arena_backend(gateway, embedder, {"retrieval": {"exclude_degraded": True}})
    assert arena is not None
    rows, _reason = await arena._vector_rows(_request(gateway, "probe"), gateway, TENANT1, 10)
    assert rows, "the first query derives and serves"
    fresh = np.random.default_rng(18).standard_normal(DIMS).astype(np.float32)
    chunk_id = _derived_id(94)
    _add_table_row(raw, chunk_id, fresh, 94)
    await insert_chunk_vectors(
        gateway,
        UUID(TENANT1),
        UUID(DOC1),
        94,
        [fresh.tolist()],
        MODEL,
        "$3::FLOAT[2560]",
        lambda vector: vector_literal(vector),
    )
    query_arena_arm._fresh_since.clear()
    rows2, reason2 = await arena._vector_rows(_request(gateway, "probe 2"), gateway, TENANT1, 40)
    assert rows2 and reason2 is None
    ids = {str(row["chunk_id"]) for row in rows2}
    assert chunk_id in ids, "the arm serves a sink-written row through the catch-up"
    keys = {frozenset(row.keys()) for row in rows2}
    assert len(keys) == 1, "every row carries the same envelope"


def _request(gateway: DuckDbGateway, semantic: str) -> Any:
    from corpus_kb.domain.models import SearchQuery
    from corpus_kb.storage.search_backend import SearchRequest

    return SearchRequest(
        conn=gateway,
        query=SearchQuery(query=semantic, k=10, tenant_id=UUID(TENANT1)),
        semantic_query=semantic,
        dynamic_predicates=[],
        degraded_pred="AND cv.degraded = FALSE",
        over_retrieve_n=0,
        reasons=[],
    )


async def test_fresh_verdict_short_circuits_the_probe(write_gw) -> None:
    """The TTL window skips the probe entirely (the fresh branch)."""
    from corpus_kb.handlers.query_arena_arm import maybe_arena_backend
    from tests.test_arena_kernel import ModelStubEmbedder

    _raw, gateway, matrix, _db = write_gw
    embedder = ModelStubEmbedder(matrix)
    arena = maybe_arena_backend(gateway, embedder, {"retrieval": {"exclude_degraded": True}})
    assert arena is not None
    rows, _reason = await arena._vector_rows(_request(gateway, "probe"), gateway, TENANT1, 10)
    assert rows
    rows2, reason2 = await arena._vector_rows(_request(gateway, "probe"), gateway, TENANT1, 10)
    assert rows2 and reason2 is None, "the second query rides the fresh verdict"


async def test_sink_guards_skip_without_landing(write_gw) -> None:
    """Empty, ragged, and model-switching batches cost nothing."""
    from corpus_kb.handlers.arena_write_arm import ArenaWriteSink, sink_for_gateway

    _raw, gateway, _matrix, db = write_gw
    root = arena_root(str(db))
    derive_arena(gateway._conn, root, TENANT1, MODEL)
    sink = ArenaWriteSink(root)
    await sink.append(TENANT1, MODEL, [], [])
    await sink.append(TENANT1, MODEL, ["a", "b"], [1.0, 2.0])
    meta = read_delta_meta(root / TENANT1)
    assert meta is None or meta.rows == 0, "the guard batches never land"
    await sink.append(TENANT1, "other-model", ["a"], [[0.0] * DIMS])
    meta = read_delta_meta(root / TENANT1)
    assert meta is None or meta.rows == 0, "the model-switching batch never lands"
    assert sink_for_gateway(object()) is None, "a gateway without a path has no sink"
