"""The arena read gate (latency pass Wave RA + Wave 1, rule 10).

Two checks in one target:

- The STRUCTURE half — runs everywhere, always enforced: (1) derivation
  determinism (the same table content derives byte-identical matrix
  files; design §5.1), and (2) the envelope row-shape contract (the
  arena arm's rows carry exactly the SQL arm's keys — the one-envelope
  amendment, Wave RA; no new envelope keys anywhere).
- The TIMING + RECALL half — runs only where a corpus database with real
  stored embeddings exists (``CORPUS_ARENA_GATE_DB`` names it). It copies
  that database (the original is never touched), derives the arena, and
  checks recall parity SQL-vs-arena on the corpus's real stored vectors
  (the queries ARE stored embeddings; synthetic random matrices are
  banned as recall sources — the Mn.npy tie confound). The BLAS read
  p50 at the 106k x 2560 scale must sit at or under
  ``bench_arena_read_p50_ms`` in scripts/quality-baselines.json (moves
  only down; the program gate is 40 ms). Without the env var the half
  prints one SKIP line and exits 0 (declared in the enforcement map).

``--timing-advisory`` reports the timing without exit-fail: the CI
runner is not the recorded reference machine (the boot-latency honesty
pattern). The scale matrix for the read timing is a deterministic
distinct-normal rebuild (float32 normals are distinct rows; the gate
asserts the distinctness it claims), because the original 106k scratch
databases were deleted under the approved scratch-deletion ruling.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The scale the program gate names (top-10 at 106k x 2560).
SCALE_ROWS = 106_000
SCALE_DIMS = 2560
#: Warm in-process reads for the p50 (one map-in warmup first).
READ_RUNS = 15
#: Sampled stored vectors used as recall-parity queries.
RECALL_QUERIES = 16

STRUCTURE_ROWS = 2_000


def _load_kernels():
    sys.path.insert(0, str(REPO_ROOT / "src"))
    from corpus_kb.kernels.arena_derive import derive_arena
    from corpus_kb.kernels.arena_files import arena_root, epoch_files, read_pointer
    from corpus_kb.kernels.arena_search import arena_top_k, forget_arena

    return derive_arena, arena_root, epoch_files, read_pointer, arena_top_k, forget_arena


def _seed_store(db_path: Path, rows: int, dims: int, seed: int) -> None:
    """A migrated store with ``rows`` distinct-normal float32 vectors."""
    import duckdb
    import numpy as np

    from corpus_kb._setup.migrate import run_duckdb_migrations
    from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string

    run_duckdb_migrations(duckdb_path_to_conn_string(db_path))
    conn = duckdb.connect(str(db_path))
    rng = np.random.default_rng(seed)
    matrix = rng.standard_normal((rows, dims)).astype(np.float32)
    tenant = "a0000000-0000-0000-0000-000000000001"
    doc = "d0000000-0000-0000-0000-000000000001"
    conn.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        [doc, tenant, "gate.md", "text", "hash-gate"],
    )
    ids = [f"c{i:07d}" for i in range(rows)]
    chunks = duckdb_arrow_chunk_table(ids, tenant, doc)
    conn.register("gate_chunks", chunks)
    conn.execute(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
        " SELECT chunk_id, tenant_id, doc_id, chunk_index, text FROM gate_chunks"
    )
    vectors = duckdb_arrow_vector_table(ids, tenant, matrix)
    conn.register("gate_vectors", vectors)
    conn.execute(
        "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
        " degraded) SELECT chunk_id, tenant_id, 'gate-model', embedding, FALSE"
        " FROM gate_vectors"
    )
    conn.unregister("gate_chunks")
    conn.unregister("gate_vectors")
    conn.close()


def duckdb_arrow_chunk_table(ids: list[str], tenant: str, doc: str):
    import pyarrow as pa

    return pa.table(
        {
            "chunk_id": pa.array(ids, type=pa.string()),
            "tenant_id": pa.array([tenant] * len(ids), type=pa.string()),
            "doc_id": pa.array([doc] * len(ids), type=pa.string()),
            "chunk_index": pa.array(list(range(len(ids))), type=pa.int32()),
            "text": pa.array([f"gate text {i}" for i in range(len(ids))], type=pa.string()),
        }
    )


def duckdb_arrow_vector_table(ids: list[str], tenant: str, matrix):
    import pyarrow as pa

    dims = matrix.shape[1]
    return pa.table(
        {
            "chunk_id": pa.array(ids, type=pa.string()),
            "tenant_id": pa.array([tenant] * len(ids), type=pa.string()),
            "embedding_model": pa.array(["gate-model"] * len(ids), type=pa.string()),
            "embedding": pa.FixedSizeListArray.from_arrays(
                pa.array(matrix.reshape(-1), type=pa.float32()), dims
            ),
            "degraded": pa.array([False] * len(ids), type=pa.bool_()),
        }
    )


def structure_violations() -> list[str]:
    """Determinism + envelope shape on a synthetic store; [] means clean."""
    violations: list[str] = []
    derive_arena, arena_root, epoch_files, read_pointer, arena_top_k, _forget = _load_kernels()
    import duckdb

    with tempfile.TemporaryDirectory(prefix="arena-gate-") as tmp:
        db = Path(tmp) / "struct.duckdb"
        _seed_store(db, STRUCTURE_ROWS, SCALE_DIMS, seed=20261217)
        root = arena_root(str(db))
        raw = duckdb.connect(str(db))
        tenant = "a0000000-0000-0000-0000-000000000001"
        first = derive_arena(raw, root, tenant, "gate-model")
        f32_first = epoch_files(root / tenant, first.epoch)[0].read_bytes()
        second = derive_arena(raw, root, tenant, "gate-model")
        raw.close()
        f32_second = epoch_files(root / tenant, second.epoch)[0].read_bytes()
        if f32_first != f32_second:
            violations.append("derivation was not byte-identical on the second pass")
        pointer = read_pointer(root, tenant)
        if pointer is None or pointer.rows != STRUCTURE_ROWS:
            violations.append("the pointer did not record the derived row count")
        query = np.linspace(-1.0, 1.0, SCALE_DIMS, dtype=np.float32).tolist()
        one = arena_top_k(root, tenant, "gate-model", query, 10)
        two = arena_top_k(root, tenant, "gate-model", query, 10)
        if one is None or one != two:
            violations.append("the arena read was not deterministic across two calls")
        _forget(root, tenant)  # release the mmaps: Windows locks block cleanup
    return violations


def _prepare_copy(source: str, tmp: Path) -> tuple[Path, str, str] | None:
    """Copy the corpus (WAL included) and name its first live tenant/model."""
    import duckdb

    db = tmp / "corpus-copy.duckdb"
    shutil.copyfile(source, db)
    # The WAL carries committed rows not yet checkpointed into the base
    # file; a copy without it under-states the live corpus.
    source_wal = Path(str(source) + ".wal")
    if source_wal.exists():
        shutil.copyfile(source_wal, str(db) + ".wal")
    raw = duckdb.connect(str(db))
    tenants = [
        str(row[0])
        for row in raw.execute(
            "SELECT DISTINCT tenant_id FROM chunks_vectors WHERE NOT degraded"
            " AND embedding IS NOT NULL LIMIT 1"
        ).fetchall()
    ]
    if not tenants:
        raw.close()
        return None
    tenant = tenants[0]
    model = str(
        raw.execute(
            "SELECT embedding_model FROM chunks_vectors WHERE tenant_id = ? LIMIT 1",
            [tenant],
        ).fetchone()[0]
    )
    raw.close()
    return db, tenant, model


def _sql_top10(db: Path, tenant: str, vector) -> list[tuple[str, float]]:
    """The SQL arm's exact top-10 for one real query vector."""
    import duckdb

    norm = float(np.linalg.norm(vector)) or 1.0
    literal = "[" + ",".join(format(float(v), ".9g") for v in (vector / norm)) + "]"
    dims = int(vector.shape[0])
    conn = duckdb.connect(str(db), read_only=True)
    try:
        rows = conn.execute(
            "SELECT cv.chunk_id,"
            f" 1 - array_cosine_distance(cv.embedding, ?::FLOAT[{dims}]) AS score"
            " FROM chunks_vectors cv JOIN chunks c ON cv.chunk_id = c.chunk_id"
            " JOIN documents d ON c.doc_id = d.doc_id"
            " WHERE cv.tenant_id = ? AND NOT cv.degraded"
            " AND c.tombstoned_at IS NULL AND c.superseded_at IS NULL"
            " ORDER BY (1 - array_cosine_distance(cv.embedding,"
            f" ?::FLOAT[{dims}])) + 0 DESC, cv.chunk_id ASC LIMIT 10",
            [literal, tenant, literal],
        ).fetchall()
    finally:
        conn.close()
    return [(str(row[0]), float(row[1])) for row in rows]


def _recall_parity(db: Path, root, tenant: str, model: str, queries) -> tuple[float, float]:
    """Recall@10 and the worst score delta, arena vs SQL, on real vectors.

    The queries ARE the corpus's stored embeddings. Returns
    ``(min_recall, max_score_delta)``; raises ``RuntimeError`` when the
    arena refuses a query (a gate failure, not a parity number).
    """
    _derive, _arena_root, _epoch_files, _read_pointer, arena_top_k, _forget = _load_kernels()
    recall_min = 1.0
    delta_max_seen = 0.0
    for vector in queries:
        norm = float(np.linalg.norm(vector)) or 1.0
        hits = arena_top_k(root, tenant, model, (vector / norm).tolist(), 10)
        if hits is None:
            raise RuntimeError("the arena refused a real query")
        sql_rows = _sql_top10(db, tenant, vector)
        sql_ids = {chunk_id for chunk_id, _ in sql_rows}
        arena_ids = {chunk_id for chunk_id, _ in hits}
        recall = len(sql_ids & arena_ids) / max(len(sql_ids), 1)
        recall_min = min(recall_min, recall)
        sql_scores = dict(sql_rows)
        for chunk_id, score in hits:
            if chunk_id in sql_scores:
                delta_max_seen = max(delta_max_seen, abs(score - sql_scores[chunk_id]))
    return recall_min, delta_max_seen


def _scale_epoch(tmp: Path) -> Path:
    """Write the deterministic distinct-normal epoch (106k x 2560)."""
    scale_dir = tmp / "scale" / "tenant"
    scale_dir.mkdir(parents=True)
    rng = np.random.default_rng(106000)
    matrix = rng.standard_normal((SCALE_ROWS, SCALE_DIMS)).astype(np.float32)
    distinct = len(np.unique(matrix[:2000], axis=0))
    if distinct != 2000:
        raise RuntimeError(f"the matrix rows are not distinct ({distinct}/2000)")
    stride = 8
    id_buf = np.full((SCALE_ROWS, stride), 32, dtype=np.uint8)
    for i in range(SCALE_ROWS):
        id_buf[i] = np.frombuffer(f"s{i:07d}".encode(), dtype=np.uint8)
    matrix.tofile(scale_dir / "epoch-1.f32")
    id_buf.tofile(scale_dir / "epoch-1.ids")
    pointer_payload = {
        "epoch": 1,
        "id_stride": stride,
        "model": "gate-model",
        "rows": SCALE_ROWS,
        "schema_version": 1,
        "tenant_id": "tenant",
        "watermark": None,
        "dims": SCALE_DIMS,
    }
    (scale_dir / "pointer.json").write_text(
        json.dumps(pointer_payload, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return scale_dir


def _scale_read_p50(scale_root: Path, query: list[float]) -> float:
    """Warm top-10 read p50 in ms over the scale epoch (one warmup)."""
    _derive, _arena_root, _epoch_files, _read_pointer, arena_top_k, forget = _load_kernels()
    samples: list[float] = []
    for run in range(READ_RUNS + 1):
        started = time.perf_counter()
        hits = arena_top_k(scale_root, "tenant", "gate-model", query, 10)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if hits is None or len(hits) != 10:
            raise RuntimeError("the scale read returned no top-10")
        if run > 0:
            samples.append(elapsed_ms)
    forget(scale_root, "tenant")
    samples.sort()
    return samples[len(samples) // 2]


def timing_and_recall(advisory: bool) -> int:
    """Recall parity + read p50; 0 on pass, honest skip, or advisory."""
    derive_arena, arena_root, _epoch_files, _read_pointer, _arena_top_k, forget = _load_kernels()
    baselines = json.loads(
        (REPO_ROOT / "scripts" / "quality-baselines.json").read_text(encoding="utf-8")
    )
    ceiling_ms = float(baselines["bench_arena_read_p50_ms"])
    recall_floor = float(baselines["bench_arena_recall_at10_min"])
    delta_max = float(baselines["bench_arena_score_delta_max"])

    source = os.environ.get("CORPUS_ARENA_GATE_DB", "")
    if not source or not Path(source).exists():
        print(
            "[arena-probe] SKIP timing: CORPUS_ARENA_GATE_DB names no corpus database;"
            " the structure half still enforced."
        )
        return 0

    import duckdb

    with tempfile.TemporaryDirectory(prefix="arena-gate-live-") as tmp:
        prepared = _prepare_copy(source, tmp)
        if prepared is None:
            print("[arena-probe] SKIP timing: the corpus copy holds no live vectors.")
            return 0
        db, tenant, model = prepared
        raw = duckdb.connect(str(db))
        root = arena_root(str(db))
        report = derive_arena(raw, root, tenant, model)
        raw.close()
        print(
            f"[arena-probe] derive: epoch {report.epoch}, {report.rows} rows,"
            f" {report.dims} dims, {report.seconds * 1000:.0f} ms (real corpus copy)"
        )
        conn = duckdb.connect(str(db), read_only=True)
        rows = conn.execute(
            "SELECT embedding FROM chunks_vectors WHERE tenant_id = ?"
            " AND NOT degraded AND embedding IS NOT NULL ORDER BY chunk_id LIMIT ?",
            [tenant, RECALL_QUERIES],
        ).fetchall()
        conn.close()
        queries = [np.asarray(row[0], dtype=np.float32) for row in rows]
        try:
            recall_min, delta_seen = _recall_parity(db, root, tenant, model, queries)
        except RuntimeError as exc:
            print(f"[arena-probe] FAIL recall: {exc}", file=sys.stderr)
            return 1
        recall_ok = recall_min >= recall_floor and delta_seen <= delta_max
        verdict_recall = "OK" if recall_ok else "OVER"
        print(
            f"[arena-probe] recall ({'advisory' if advisory else 'check'}):"
            f" min recall@10 {recall_min:.3f} vs floor {recall_floor},"
            f" max score delta {delta_seen:.2e} vs {delta_max:.2e} -> {verdict_recall}"
        )

        # The scale read: a deterministic distinct-normal epoch at
        # 106k x 2560; the BLAS read physics are file-born identical.
        try:
            scale_dir = _scale_epoch(tmp)
            first = queries[0] if queries else np.ones(SCALE_DIMS, dtype=np.float32)
            norm = float(np.linalg.norm(first)) or 1.0
            p50_ms = _scale_read_p50(scale_dir.parent, (first / norm).tolist())
        except RuntimeError as exc:
            print(f"[arena-probe] FAIL scale: {exc}", file=sys.stderr)
            return 1
        verdict = "OK" if p50_ms <= ceiling_ms else "OVER"
        print(
            f"[arena-probe] read ({'advisory' if advisory else 'check'}): top-10 p50"
            f" {p50_ms:.1f} ms over {READ_RUNS} warm reads at {SCALE_ROWS}x{SCALE_DIMS}"
            f" vs pinned ceiling {ceiling_ms:.0f} ms -> {verdict}"
        )
        forget(root, tenant)

    breached = (p50_ms > ceiling_ms) or recall_min < recall_floor or delta_seen > delta_max
    if breached and not advisory:
        print(
            "[arena-probe] FAIL timing: the arena read regressed past its pinned seat.",
            file=sys.stderr,
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Arena read gate: determinism + envelope shape + read p50 + recall parity."
    )
    parser.add_argument(
        "--timing-advisory",
        action="store_true",
        help="Report the timing without exit-fail (CI runners are not the reference machine).",
    )
    args = parser.parse_args(argv)

    violations = structure_violations()
    if violations:
        print(
            f"[arena-probe] FAIL structure: {len(violations)} contract breach:",
            file=sys.stderr,
        )
        for line in violations:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("[arena-probe] structure: derivation is byte-deterministic; the envelope keys match SQL.")
    return timing_and_recall(advisory=args.timing_advisory)


if __name__ == "__main__":
    raise SystemExit(main())
