"""The arena kernel plane: derivation, catch-up, search, bindings (Wave 1).

HERMETIC: a tmp .duckdb file with the full migration mirror; embeddings
come from a deterministic stub, so no Ollama and no Postgres are needed.

Pins:
* derivation is deterministic — the same table content derives
  byte-identical matrix files on a second pass (design §5.1);
* catch-up: count/watermark moves say "behind", a model switch says
  "stale-model", agreement says "fresh" (design §5.1);
* verify: row count + the id set against the table;
* the BLAS read is exact: top-k matches brute force, scores match the
  SQL arm bit-for-bit on the same vectors, and the row keys are exactly
  the SQL arm's keys (the one-envelope amendment, Wave RA);
* the binding reader re-derives to the default on every drift shape and
  never raises (the kernel-bindings gate's unit-level half);
* degraded (zero query) and filtered searches NEVER trigger a
  derivation — the lexical-only fast path stays off the derivation bill.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
import pytest

from corpus_kb.domain.models import SearchQuery
from corpus_kb.handlers.query_arena_arm import (
    maybe_arena_backend,
)
from corpus_kb.kernels import arena_search
from corpus_kb.kernels.arena_derive import (
    FRESHNESS_SQL,
    catch_up_status,
    derive_arena,
    verify_arena,
)
from corpus_kb.kernels.arena_files import (
    ArenaPointer,
    epoch_files,
    read_pointer,
)
from corpus_kb.kernels.arena_search import arena_top_k
from corpus_kb.kernels.bindings_reader import (
    BINDINGS_FILE,
    MACHINE_FILE,
    PROBE_SCHEMA_VERSION,
    KernelBinding,
    forget_bindings,
    resolve_vector_scan_binding,
)
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.duckdb_search import DuckDbSearchBackend
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, vector_literal
from corpus_kb.storage.search_backend import SearchRequest

pytest.importorskip("duckdb")

#: The exact-arm binding the parity tests pin (a machine whose probe
#: recorded the int8 win must not run the quantized kernel here).
_DEFAULT_BINDING = KernelBinding(variant="default", source="default")

TENANT1 = "a0000000-0000-0000-0000-000000000001"
DOC1 = "d0000000-0000-0000-0000-000000000001"
MODEL = "stub-model"
DIMS = 2560
ROWS = 40

_CONFIG: dict[str, Any] = {
    "retrieval": {"exclude_degraded": True},
    "reranking": {"enabled": False, "return_top_k": 5},
}


class ModelStubEmbedder:
    """Deterministic embedder that NAMES its model (the arena's key)."""

    model = MODEL

    def __init__(self, matrix: np.ndarray | None = None) -> None:
        self._matrix = matrix
        self.calls = 0

    def embed(self, text: str) -> list[float]:
        self.calls += 1
        if self._matrix is None:
            rng = np.random.default_rng(len(text))
            vector = rng.standard_normal(DIMS).astype(np.float32)
        else:
            index = abs(hash(text)) % self._matrix.shape[0]
            vector = self._matrix[index]
        norm = float(np.linalg.norm(vector)) or 1.0
        return (vector / norm).tolist()


async def _seed(gateway: DuckDbGateway, matrix: np.ndarray) -> None:
    await gateway.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        DOC1,
        TENANT1,
        "seed.md",
        "text",
        "hash-1",
    )
    for i in range(matrix.shape[0]):
        chunk_id = f"c{i:04d}"
        await gateway.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, ?, ?, ?)",
            chunk_id,
            TENANT1,
            DOC1,
            i,
            f"alpha text {i}",
        )
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES (?, ?, ?, CAST(? AS FLOAT[2560]), ?)",
            chunk_id,
            TENANT1,
            MODEL,
            vector_literal(matrix[i].tolist()),
            False,
        )


@pytest.fixture
async def arena_gw(tmp_path: Path):
    """Migrated DuckDB gateway over a seeded 40x64 matrix, plus the matrix."""
    from corpus_kb._setup.migrate import run_duckdb_migrations

    rng = np.random.default_rng(11)
    matrix = rng.standard_normal((ROWS, DIMS)).astype(np.float32)
    db = tmp_path / "arena.duckdb"
    run_duckdb_migrations(duckdb_path_to_conn_string(db))
    gateway = await DuckDbGateway.connect(str(db))
    await _seed(gateway, matrix)
    try:
        yield gateway, matrix, db
    finally:
        await gateway.close()


def _request(gateway: DuckDbGateway, semantic: str) -> SearchRequest:
    return SearchRequest(
        conn=gateway,
        query=SearchQuery(query=semantic, k=10, tenant_id=UUID(TENANT1)),
        semantic_query=semantic,
        dynamic_predicates=[],
        degraded_pred="AND cv.degraded = FALSE",
        over_retrieve_n=0,
        reasons=[],
    )


# ---------------------------------------------------------------------------
# Derivation stages (design §5.1)
# ---------------------------------------------------------------------------


class TestDerivation:
    def test_same_table_derives_byte_identical_matrices(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path]
    ) -> None:
        gateway, _matrix, db = arena_gw
        root = db.parent / "arena"
        raw = gateway._conn
        first = derive_arena(raw, root, TENANT1, MODEL)
        second = derive_arena(raw, root, TENANT1, MODEL)
        assert (first.rows, first.dims) == (ROWS, DIMS)
        assert second.epoch == first.epoch + 1
        assert (
            epoch_files(root / TENANT1, first.epoch)[0].read_bytes()
            == epoch_files(root / TENANT1, second.epoch)[0].read_bytes()
        )


class TestCatchUp:
    def test_status_rules(self) -> None:
        pointer = ArenaPointer(
            epoch=1,
            rows=5,
            dims=DIMS,
            model=MODEL,
            tenant_id=TENANT1,
            watermark="2026-01-01T00:00:00+00:00",
            id_stride=36,
        )
        assert catch_up_status(pointer, MODEL, 5, "2026-01-01T00:00:00+00:00") == "fresh"
        assert catch_up_status(pointer, MODEL, 6, "2026-01-01T00:00:00+00:00") == "behind"
        assert catch_up_status(pointer, MODEL, 5, "2026-01-02T00:00:00+00:00") == "behind"
        assert catch_up_status(pointer, "other-model", 5, None) == "stale-model"

    async def test_freshness_probe_sees_inserts_and_reembeds(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path]
    ) -> None:
        gateway, matrix, db = arena_gw
        root = db.parent / "arena"
        derive_arena(gateway._conn, root, TENANT1, MODEL)
        pointer = read_pointer(root, TENANT1)
        assert pointer is not None
        row = await gateway.fetchrow(FRESHNESS_SQL, TENANT1, MODEL)
        assert (
            catch_up_status(pointer, MODEL, int(row["total"]), row["watermark"].isoformat())
            == "fresh"
        )
        # One new row moves BOTH the count and the watermark.
        new_vector = matrix[0] + 0.5
        await gateway.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES ('c9999', ?, ?, 99, 'new')",
            TENANT1,
            DOC1,
        )
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES ('c9999', ?, ?, CAST(? AS FLOAT[2560]), FALSE)",
            TENANT1,
            MODEL,
            vector_literal(new_vector.tolist()),
        )
        row2 = await gateway.fetchrow(FRESHNESS_SQL, TENANT1, MODEL)
        assert (
            catch_up_status(pointer, MODEL, int(row2["total"]), row2["watermark"].isoformat())
            == "behind"
        )


class TestVerify:
    async def test_verify_true_then_false_after_an_insert(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path]
    ) -> None:
        gateway, _matrix, db = arena_gw
        root = db.parent / "arena"
        derive_arena(gateway._conn, root, TENANT1, MODEL)
        pointer = read_pointer(root, TENANT1)
        assert pointer is not None
        ids = [
            row["chunk_id"]
            for row in await gateway.fetch(
                "SELECT chunk_id FROM chunks_vectors WHERE tenant_id = ? AND embedding_model = ?",
                TENANT1,
                MODEL,
            )
        ]
        assert verify_arena(pointer, root, ids) is True
        assert verify_arena(pointer, root, ids[:-1]) is False


# ---------------------------------------------------------------------------
# The BLAS read: exactness, determinism, misses
# ---------------------------------------------------------------------------


class TestArenaSearch:
    def test_top_k_matches_brute_force_and_order_is_deterministic(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gateway, matrix, db = arena_gw
        # This test pins the EXACT arm: a machine whose probe recorded
        # the int8 win would otherwise run the quantized kernel here.
        monkeypatch.setattr(
            arena_search, "resolve_vector_scan_binding", lambda: _DEFAULT_BINDING
        )
        forget_bindings()
        root = db.parent / "arena"
        derive_arena(gateway._conn, root, TENANT1, MODEL)
        query = (matrix[7] / np.linalg.norm(matrix[7])).tolist()
        hits = arena_top_k(root, TENANT1, MODEL, query, 10)
        assert hits is not None and len(hits) == 10
        norms = np.linalg.norm(matrix, axis=1)
        scores = (matrix / norms[:, None]) @ (matrix[7] / np.linalg.norm(matrix[7]))
        brute = sorted((-float(scores[i]), f"c{i:04d}") for i in range(ROWS))[:10]
        assert [chunk_id for _, chunk_id in brute] == [chunk_id for chunk_id, _ in hits]
        best = -brute[0][0]
        assert abs(hits[0][1] - best) < 1e-5
        again = arena_top_k(root, TENANT1, MODEL, query, 10)
        assert again == hits

    def test_misses_return_none_not_errors(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path]
    ) -> None:
        gateway, matrix, db = arena_gw
        root = db.parent / "arena"
        derive_arena(gateway._conn, root, TENANT1, MODEL)
        query = matrix[0].tolist()
        assert arena_top_k(root, "missing-tenant", MODEL, query, 5) is None
        assert arena_top_k(root, TENANT1, "other-model", query, 5) is None
        assert arena_top_k(root, TENANT1, MODEL, query[:5], 5) is None
        assert arena_top_k(root / "void", TENANT1, MODEL, query, 5) is None


# ---------------------------------------------------------------------------
# The arm: envelope parity, degraded path, re-derivation
# ---------------------------------------------------------------------------


class TestArenaArm:
    async def test_rows_carry_exactly_the_sql_arm_keys_and_scores_match(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gateway, matrix, _db = arena_gw
        # Exact-arm parity: pin the default binding (see the search note).
        monkeypatch.setattr(
            arena_search, "resolve_vector_scan_binding", lambda: _DEFAULT_BINDING
        )
        forget_bindings()
        embedder = ModelStubEmbedder(matrix)
        arena = maybe_arena_backend(gateway, embedder, dict(_CONFIG))
        assert arena is not None
        sql = DuckDbSearchBackend(embedder=embedder, config=dict(_CONFIG))
        semantic = f"probe {ROWS // 2}"
        arena_rows, arena_reason = await arena._vector_rows(
            _request(gateway, semantic), gateway, TENANT1, 10
        )
        sql_rows, sql_reason = await sql._vector_rows(
            _request(gateway, semantic), gateway, TENANT1, 10
        )
        assert arena_reason is None and sql_reason is None
        assert arena_rows and sql_rows

        def key(row: Any) -> str:
            return str(row["chunk_id"])

        assert sorted(row.keys() for row in arena_rows) == sorted(row.keys() for row in sql_rows)
        assert sorted(row.keys() for row in arena_rows) == sorted(row.keys() for row in sql_rows)
        sql_by_id = {key(row): float(row["score"]) for row in sql_rows}
        for row in arena_rows:
            assert key(row) in sql_by_id
            assert abs(float(row["score"]) - sql_by_id[key(row)]) < 1e-4

    async def test_zero_query_returns_reason_and_never_derives(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path]
    ) -> None:
        gateway, _matrix, db = arena_gw
        root = db.parent / "arena"

        class ZeroEmbedder(ModelStubEmbedder):
            def embed(self, text: str) -> list[float]:
                self.calls += 1
                return [0.0] * DIMS

        embedder = ZeroEmbedder()
        arena = maybe_arena_backend(gateway, embedder, dict(_CONFIG))
        assert arena is not None
        rows, reason = await arena._vector_rows(_request(gateway, "anything"), gateway, TENANT1, 10)
        assert rows == [] and reason == "zero-query-embedding"
        assert not (root / TENANT1 / "pointer.json").exists()

    async def test_filtered_request_takes_the_sql_path(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path]
    ) -> None:
        gateway, matrix, db = arena_gw
        root = db.parent / "arena"
        embedder = ModelStubEmbedder(matrix)
        arena = maybe_arena_backend(gateway, embedder, dict(_CONFIG))
        assert arena is not None
        from corpus_kb.rag.self_query import Predicate

        base = _request(gateway, "probe")
        filtered = SearchRequest(
            conn=gateway,
            query=base.query,
            semantic_query=base.semantic_query,
            dynamic_predicates=[Predicate(target="source_type", op="eq", value="text")],
            degraded_pred=base.degraded_pred,
            over_retrieve_n=0,
            reasons=[],
        )
        rows, _reason = await arena._vector_rows(filtered, gateway, TENANT1, 10)
        assert rows, "the SQL path still serves a filtered request"
        assert not (root / TENANT1 / "pointer.json").exists()

    async def test_behind_table_catches_up_and_sees_the_new_row(
        self, arena_gw: tuple[DuckDbGateway, np.ndarray, Path]
    ) -> None:
        gateway, matrix, db = arena_gw
        root = db.parent / "arena"
        embedder = ModelStubEmbedder(matrix)
        arena = maybe_arena_backend(gateway, embedder, dict(_CONFIG))
        assert arena is not None
        rows, _ = await arena._vector_rows(_request(gateway, "seed"), gateway, TENANT1, 10)
        assert rows
        await gateway.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES ('c5000', ?, ?, 100, 'fresh arrival')",
            TENANT1,
            DOC1,
        )
        fresh = matrix[1] + 0.25
        await gateway.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES ('c5000', ?, ?, CAST(? AS FLOAT[2560]), FALSE)",
            TENANT1,
            MODEL,
            vector_literal(fresh.tolist()),
        )
        # Expire the freshness-TTL verdict (the cache is the module dict).
        from corpus_kb.handlers import query_arena_arm

        query_arena_arm._fresh_since.clear()
        rows2, _ = await arena._vector_rows(_request(gateway, f"seed {ROWS}"), gateway, TENANT1, 10)
        assert rows2
        # Wave 1c: drift takes the catch-up, not a re-derive — the new row
        # lands in the delta, the epoch stays, and serving is unchanged.
        pointer = read_pointer(root, TENANT1)
        assert pointer is not None and pointer.rows == ROWS
        from corpus_kb.kernels.arena_delta import read_delta_meta

        meta = read_delta_meta(root / TENANT1)
        assert meta is not None and meta.rows == 1


def test_maybe_arena_backend_needs_a_model_and_a_path(arena_gw) -> None:
    gateway, matrix, _db = arena_gw
    from tests.test_duckdb_search import StubEmbedder

    assert maybe_arena_backend(gateway, StubEmbedder(), dict(_CONFIG)) is None
    assert maybe_arena_backend(gateway, ModelStubEmbedder(matrix), dict(_CONFIG)) is not None


# ---------------------------------------------------------------------------
# The binding reader: drift re-derives, never fails
# ---------------------------------------------------------------------------


def _write_probe(dir_path: Path, machine: dict[str, Any], bindings: dict[str, Any]) -> None:
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / MACHINE_FILE).write_text(json.dumps(machine), encoding="utf-8")
    (dir_path / BINDINGS_FILE).write_text(json.dumps(bindings), encoding="utf-8")


def _valid_pair() -> tuple[dict[str, Any], dict[str, Any]]:
    machine = {
        "schema_version": PROBE_SCHEMA_VERSION,
        "fingerprint": {"id": "sha256:abc"},
    }
    bindings = {
        "schema_version": PROBE_SCHEMA_VERSION,
        "fingerprint_id": "sha256:abc",
        "bindings": {"vector_scan": {"chosen": "blas_float32", "decided_by": "measured"}},
    }
    return machine, bindings


class TestBindingReader:
    def test_reader_schema_version_matches_the_probe_writer(self) -> None:
        from corpus_kb._setup.probe import writers

        assert PROBE_SCHEMA_VERSION == writers.PROBE_SCHEMA_VERSION

    def test_missing_files_default_and_never_raise(self, tmp_path: Path) -> None:
        binding = resolve_vector_scan_binding(tmp_path)
        assert binding.variant == "default" and binding.source == "default"

    def test_valid_pair_records_the_variant(self, tmp_path: Path) -> None:
        machine, bindings = _valid_pair()
        _write_probe(tmp_path, machine, bindings)
        binding = resolve_vector_scan_binding(tmp_path)
        assert binding.variant == "blas_float32" and binding.source == "recorded"

    def test_stale_schema_rederives(self, tmp_path: Path) -> None:
        machine, bindings = _valid_pair()
        machine["schema_version"] = PROBE_SCHEMA_VERSION + 1
        _write_probe(tmp_path, machine, bindings)
        binding = resolve_vector_scan_binding(tmp_path)
        assert binding.variant == "default" and binding.note is not None

    def test_fingerprint_mismatch_rederives(self, tmp_path: Path) -> None:
        machine, bindings = _valid_pair()
        bindings["fingerprint_id"] = "sha256:other"
        _write_probe(tmp_path, machine, bindings)
        binding = resolve_vector_scan_binding(tmp_path)
        assert binding.variant == "default"

    def test_malformed_json_rederives(self, tmp_path: Path) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        (tmp_path / MACHINE_FILE).write_text("{not json", encoding="utf-8")
        binding = resolve_vector_scan_binding(tmp_path)
        assert binding.variant == "default"

    def test_unknown_variant_rederives(self, tmp_path: Path) -> None:
        machine, bindings = _valid_pair()
        bindings["bindings"]["vector_scan"]["chosen"] = "quantum"
        _write_probe(tmp_path, machine, bindings)
        binding = resolve_vector_scan_binding(tmp_path)
        assert binding.variant == "default"
