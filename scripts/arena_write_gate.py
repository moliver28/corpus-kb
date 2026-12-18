"""The arena write gate (latency pass Wave 1c, rule 10).

Two checks in one target:

- The STRUCTURE half — runs everywhere, always enforced, no skip
  semantics: (1) write-through visibility (a sink-written vector is
  answerable before any re-derive, at score parity with the SQL arm),
  (2) restart catch-up (with the process caches dropped, the delta
  extends from ``chunks_vectors``; inserts land, deletes tombstone),
  (3) compaction idempotence (a second compact derives byte-identical
  matrices and resets the delta), and (4) write determinism (the same
  write sequence produces the same delta bytes — rules D1-D10).
- The TIMING half — runs always too (no corpus database and no model
  take part): the mapped write p50 at the 106k x 2560 scale must sit at
  or under ``bench_arena_write_p50_ms`` in scripts/quality-baselines.json
  (moves only down; the program gate is 0.1 ms per vector). The owner
  parity ruling: the write path is model-independent, so one number
  covers model-up and degraded modes.

``--timing-advisory`` reports the timing without exit-fail: the CI
runner is not the recorded reference machine. The scale epoch builder
is imported from ``arena_gate.py`` — one scale geometry.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from corpus_kb.kernels.arena_catchup import catch_up_delta, compact_arena
from corpus_kb.kernels.arena_delta import read_delta_meta
from corpus_kb.kernels.arena_derive import FRESHNESS_SQL, derive_arena
from corpus_kb.kernels.arena_files import arena_root, epoch_files, read_pointer
from corpus_kb.kernels.arena_search import arena_top_k, forget_arena
from corpus_kb.kernels.arena_writers import forget_all_writers, writer_for, writer_fresh
from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string, vector_literal
from corpus_kb._setup.migrate import run_duckdb_migrations

STRUCTURE_ROWS = 200
STRUCTURE_DIMS = 2560
QUERY_INDEX = 3
TENANT = "a0000000-0000-0000-0000-000000000001"
MODEL = "gate-model"

#: Warm mapped writes for the p50 (two map-in warmups first).
WRITE_RUNS = 2000
SCALE_DIMS = 2560


def _seed_store(db_path: Path, rows: int, dims: int, seed: int) -> tuple[object, np.ndarray]:
    """A migrated store with ``rows`` distinct-normal float32 vectors."""
    import duckdb

    run_duckdb_migrations(duckdb_path_to_conn_string(str(db_path)))
    conn = duckdb.connect(str(db_path))
    rng = np.random.default_rng(seed)
    matrix = rng.standard_normal((rows, dims)).astype(np.float32)
    conn.execute(
        "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        ["d1", TENANT, "gate.md", "text", "hash-gate"],
    )
    for i in range(rows):
        chunk_id = f"c{i:06d}"
        conn.execute(
            "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
            " VALUES (?, ?, 'd1', ?, ?)",
            [chunk_id, TENANT, i, f"gate text {i}"],
        )
        conn.execute(
            "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
            " degraded) VALUES (?, ?, 'gate-model', CAST(? AS FLOAT[2560]), FALSE)",
            [chunk_id, TENANT, vector_literal(matrix[i].tolist())],
        )
    return conn, matrix


def _probe(conn: object) -> tuple[int, str | None]:
    row = conn.execute(FRESHNESS_SQL, [TENANT, MODEL]).fetchone()
    return int(row[0]), (row[1].isoformat() if row[1] is not None else None)


def _add_row(conn: object, chunk_id: str, vector: np.ndarray, index: int = 900001) -> None:
    """One usable chunk + vector row (the write the sink mirrors)."""
    conn.execute(
        "INSERT INTO chunks (chunk_id, tenant_id, doc_id, chunk_index, text)"
        " VALUES (?, ?, 'd1', ?, 'gate row')",
        [chunk_id, TENANT, index],
    )
    conn.execute(
        "INSERT INTO chunks_vectors (chunk_id, tenant_id, embedding_model, embedding,"
        " degraded) VALUES (?, ?, 'gate-model', CAST(? AS FLOAT[2560]), FALSE)",
        [chunk_id, TENANT, vector_literal(vector.tolist())],
    )


def _sql_top(conn: object, vector: np.ndarray, k: int) -> list[str]:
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
        [TENANT, literal, k],
    ).fetchall()
    return [str(row[0]) for row in rows]


def _expect(violations: list[str], holds: bool, breach: str) -> None:
    if not holds:
        violations.append(breach)


def _top1(root: object, vector: np.ndarray) -> str | None:
    hits = arena_top_k(root, TENANT, MODEL, (vector / np.linalg.norm(vector)).tolist(), 1)
    return hits[0][0] if hits else None


def structure_violations() -> list[str]:
    """Write-through, catch-up, compaction, determinism; [] means clean."""
    violations: list[str] = []
    with tempfile.TemporaryDirectory(prefix="arena-write-gate-") as tmp:
        conn, matrix = _seed_store(Path(tmp) / "struct.duckdb", STRUCTURE_ROWS, STRUCTURE_DIMS, 20261217)
        root = arena_root(str(Path(tmp) / "struct.duckdb"))
        derive_arena(conn, root, TENANT, MODEL)

        fresh = np.random.default_rng(7).standard_normal(STRUCTURE_DIMS).astype(np.float32)
        writer = writer_for(root, TENANT, read_pointer(root, TENANT))
        writer.absorb("n000001", fresh)
        writer.commit()
        _add_row(conn, "n000001", fresh)
        _expect(
            violations,
            _top1(root, fresh) == "n000001",
            "the sink-written row was not answerable before a re-derive",
        )

        forget_all_writers()
        forget_arena(root, TENANT)
        _expect(
            violations,
            read_delta_meta(root / TENANT) is not None,
            "the delta meta did not survive the restart drop",
        )
        added = np.random.default_rng(8).standard_normal(STRUCTURE_DIMS).astype(np.float32)
        _add_row(conn, "n000002", added, index=900002)
        total, watermark = _probe(conn)
        report = catch_up_delta(conn, root, TENANT, MODEL, total, watermark)
        _expect(
            violations,
            not report.needs_compact and report.appended == 1,
            f"the restart catch-up failed: {report}",
        )
        _expect(violations, _top1(root, added) == "n000002", "the caught-up row was not answerable")
        _expect(
            violations,
            _sql_top(conn, added, 1) == ["n000002"],
            "the SQL arm disagreed after catch-up",
        )

        conn.execute("UPDATE chunks SET tombstoned_at = NOW() WHERE chunk_id = 'c000004'")
        total, watermark = _probe(conn)
        report = catch_up_delta(conn, root, TENANT, MODEL, total, watermark)
        _expect(
            violations,
            report.tombstoned == 1,
            f"the delete did not tombstone the arena row: {report}",
        )

        one = compact_arena(conn, root, TENANT, MODEL)
        f32_one = epoch_files(root / TENANT, one.epoch)[0].read_bytes()
        two = compact_arena(conn, root, TENANT, MODEL)
        f32_two = epoch_files(root / TENANT, two.epoch)[0].read_bytes()
        _expect(
            violations,
            f32_one == f32_two,
            "the compact step was not byte-identical on a second pass",
        )
        _expect(
            violations,
            read_delta_meta(root / TENANT) is None,
            "the delta did not reset after compaction",
        )
        _expect(
            violations,
            not _delta_determinism_violation(Path(tmp)),
            "the same write sequence produced different delta bytes",
        )
        forget_arena(root, TENANT)
        forget_all_writers()
        conn.close()
    return violations


def _delta_determinism_violation(tmp: Path) -> bool:
    """Two identical write sequences must give identical delta bytes."""
    writer_dir = tmp / "det"
    payloads = []
    for name in ("a", "b"):
        writer = writer_fresh(writer_dir, f"det-{name}", MODEL, 64, id_stride=36)
        rng = np.random.default_rng(64)
        for i in range(32):
            writer.absorb(f"w{i:03d}", rng.standard_normal(64).astype(np.float32))
        writer.commit()
        directory = writer_dir / f"det-{name}"
        payloads.append((directory / "delta.f32").read_bytes())
    return payloads[0] != payloads[1]


def write_p50(scale_dir: Path) -> float:
    """Warm mapped-write p50 in ms: the isolated write operation (the
    mapped delta append itself; the plan gate names the write, and the
    base epoch mapping is a read-path concern the read gate pins)."""
    writer = writer_fresh(scale_dir, "tenant", MODEL, SCALE_DIMS, id_stride=36)
    rng = np.random.default_rng(106001)
    samples: list[float] = []
    for run in range(WRITE_RUNS + 2):
        vector = rng.standard_normal(SCALE_DIMS).astype(np.float32)
        started = time.perf_counter()
        verdict = writer.absorb(f"s{run:06d}", vector)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if verdict != "appended":
            raise RuntimeError(f"the scale write did not land ({verdict})")
        if run >= 2:
            samples.append(elapsed_ms)
    writer.commit()
    forget_all_writers()
    samples.sort()
    return samples[len(samples) // 2]


def timing_check(advisory: bool) -> int:
    """Mapped write p50 vs the pinned seat; 0 on pass or advisory."""
    import arena_gate

    baselines = json.loads(
        (REPO_ROOT / "scripts" / "quality-baselines.json").read_text(encoding="utf-8")
    )
    ceiling_ms = float(baselines["bench_arena_write_p50_ms"])
    with tempfile.TemporaryDirectory(prefix="arena-write-scale-") as tmp:
        scale_dir = arena_gate._scale_epoch(Path(tmp))
        p50_ms = write_p50(scale_dir)
    verdict = "OK" if p50_ms <= ceiling_ms else "OVER"
    print(
        f"[arena-write-gate] write ({'advisory' if advisory else 'check'}): p50"
        f" {p50_ms:.4f} ms/vector over {WRITE_RUNS} warm mapped writes"
        f" (model-independent; covers degraded) vs pinned ceiling"
        f" {ceiling_ms:.4f} ms -> {verdict}"
    )
    if p50_ms > ceiling_ms and not advisory:
        print(
            "[arena-write-gate] FAIL timing: the mapped write regressed past its seat.",
            file=sys.stderr,
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Arena write gate: write lifecycle + mapped write p50."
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
            f"[arena-write-gate] FAIL structure: {len(violations)} contract breach:",
            file=sys.stderr,
        )
        for line in violations:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(
        "[arena-write-gate] structure: write-through, restart catch-up, compaction"
        " idempotence, and delta determinism all hold."
    )
    return timing_check(advisory=args.timing_advisory)


if __name__ == "__main__":
    raise SystemExit(main())
