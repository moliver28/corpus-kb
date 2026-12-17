"""The ingest statement-time bench gate (engine latency Wave 2b, rule 10).

One timed pass writes one synthetic document on the measured trace shape
(8 chunks; 96 statement rows + 58 shadow_chunks + 56 shadow_vectors plus
the document/chunk/vector core) through the REAL engine seams:
``store_chunks_duckdb``, ``store_vectors``, ``StatementStore``,
``ShadowIngestWriter``, and the content-sha upsert. The p50 over five
passes must sit at or under the ``bench_ingest_writes_p50_ms`` ceiling in
scripts/quality-baselines.json (Wave 2b gate: <0.3 s per 8 chunks against
the 2.98 s pre-Arrow measurement; the ceiling moves only down).

Honest skips (a SKIP line, exit 0): duckdb absent. ``--timing-advisory``
prints the measured p50 and verdict but never fails: the CI runner is not
the recorded reference machine (the boot-latency honesty pattern,
declared in the enforcement map).

The gated metric is STATEMENT time — the span of every executor call
(``_run_sync``, reads included), the same span the design pass profiled
when it measured 2.98 s of statement time per 8 chunks over 233
statements. Python-side Arrow table build rides between statements and
is not counted, exactly like the per-row bind loops it replaces.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parent.parent

TENANT = "a0000000-0000-0000-0000-000000000001"
#: The measured trace shape per 8-chunk document (design pass, 2026-12-11).
STATEMENT_ROWS = 96
SHADOW_CHUNKS = 58
SHADOW_VECTORS = 56
CHUNKS_PER_DOC = 8
BENCH_RUNS = 5


def load_ceiling() -> int:
    """The pinned ceiling in milliseconds from quality-baselines.json."""
    baselines = json.loads(
        (REPO_ROOT / "scripts" / "quality-baselines.json").read_text(encoding="utf-8")
    )
    return int(baselines["bench_ingest_writes_p50_ms"])


def _build_fixture(gateway: Any) -> Any:
    """The write unit closure for one fresh document id."""
    """The write unit for one fresh document id; returns nothing."""
    from corpus_kb.chunking.hierarchy_tree import (
        LEVEL_CHILD,
        LEVEL_CHUNK,
        LEVEL_PARENT,
        HierarchyNode,
        HierarchyTree,
    )
    from corpus_kb.statements.atomize import StatementAtom
    from corpus_kb.statements.store import StatementStore
    from corpus_kb.storage.document_content_sha import upsert_document_content_sha
    from corpus_kb.tools.ingest_store_chunks import store_chunks_duckdb, store_vectors
    from corpus_kb.tools.ingest_store_vectors_arrow import vector_row
    from corpus_kb.tools.shadow_writer import ShadowIngestWriter
    from corpus_kb.utils.models import Chunk

    async def write_unit(pass_index: int) -> int:
        doc_id = f"d2000000-0000-0000-0000-{pass_index:012d}"
        await gateway.execute(
            "INSERT INTO documents (doc_id, tenant_id, source, source_type, file_hash)"
            " VALUES (?, ?, ?, 'text', ?)",
            doc_id,
            TENANT,
            f"bench-{pass_index}.md",
            f"hash-{pass_index}",
        )
        chunks = [
            Chunk(
                chunk_id=str(uuid4()),
                document_id=doc_id,
                text=f"bench chunk {pass_index}:{i} " + "word " * 210,
                source_type="text",
                sibling_order=i,
                chunk_hash=f"bench-hash-{pass_index}-{i}",
                embedding=[float((i + j) % 7) / 7.0 for j in range(2560)],
            )
            for i in range(CHUNKS_PER_DOC)
        ]
        await store_chunks_duckdb(gateway, TENANT, chunks)
        v1024 = {chunk.chunk_id: [0.5] * 1024 for chunk in chunks}
        rows = [vector_row(TENANT, chunk, "bench-model", 2560, v1024) for chunk in chunks]
        await store_vectors(gateway, TENANT, rows)
        atoms = [
            StatementAtom(
                chunk_id=chunks[i % CHUNKS_PER_DOC].chunk_id,
                document_id=doc_id,
                text=f"statement {pass_index}:{i} asserts a fact about chunk {i}.",
                template_id="bench",
                start_char=0,
                end_char=32,
                entities=[],
                exchange_id=None,
            )
            for i in range(STATEMENT_ROWS)
        ]
        written = await StatementStore(gateway, TENANT).store_statements(
            atoms, model_version="bench", prompt_version="bench"
        )
        assert written == STATEMENT_ROWS, f"statement rows landed {written}"
        await upsert_document_content_sha(gateway, TENANT, doc_id, f"sha-{pass_index}")
        parents = [HierarchyNode(key=f"p{i}", level=LEVEL_PARENT, seq=i, text=f"p{i}",
                                 token_count=4, start_char=i, end_char=i + 8,
                                 boundary="para", parent_key=None) for i in range(4)]
        mids = [HierarchyNode(key=f"c{i}", level=LEVEL_CHUNK, seq=4 + i, text=f"c{i}",
                              token_count=2, start_char=i, end_char=i + 4,
                              boundary="para", parent_key=f"p{i % 4}") for i in range(18)]
        kids = [HierarchyNode(key=f"k{i}", level=LEVEL_CHILD, seq=22 + i, text=f"k{i}",
                              token_count=1, start_char=i, end_char=i + 2,
                              boundary="para", parent_key=f"c{i % 18}") for i in range(36)]
        tree = HierarchyTree(
            doc_id=doc_id, path="main", nodes=tuple(parents + mids + kids)
        )
        vector_keys = ([f"p{i}" for i in range(4)] + [f"c{i}" for i in range(18)]
                        + [f"k{i}" for i in range(34)])
        vectors = {key: [0.25] * 1024 for key in vector_keys[:SHADOW_VECTORS]}
        cc, vc = await ShadowIngestWriter(gateway, TENANT).store_tree(
            tree, vectors_1024=vectors, embedding_model="bench-model"
        )
        assert (cc, vc) == (SHADOW_CHUNKS, SHADOW_VECTORS), f"shadow landed {(cc, vc)}"
        return written

    return write_unit


class _StatementClock:
    """Accumulates executor spans on the gateway in place (the metric).

    ``install`` wraps the gateway's ``_run_sync`` shim — every read and
    write rides one closure through it, so the accumulated total IS the
    statement-time metric the design pass profiled.
    """

    def __init__(self, gateway: Any) -> None:
        self.statement_ms = 0.0
        original = gateway._run_sync

        async def timed_run_sync(fn: Any) -> Any:
            started = time.perf_counter()
            try:
                return await original(fn)
            finally:
                self.statement_ms += (time.perf_counter() - started) * 1000.0

        gateway._run_sync = timed_run_sync  # type: ignore[method-assign]

    def reset(self) -> None:
        self.statement_ms = 0.0


async def _measure() -> tuple[list[float], list[float]]:
    """Per-pass (statement_ms, wall_ms) over BENCH_RUNS fresh documents."""
    from corpus_kb._setup.migrate import run_duckdb_migrations
    from corpus_kb.storage.duckdb_support import duckdb_path_to_conn_string
    from corpus_kb.storage.gateway import DuckDbGateway

    with tempfile.TemporaryDirectory() as scratch:
        db = Path(scratch) / "bench_writes.duckdb"
        run_duckdb_migrations(duckdb_path_to_conn_string(str(db)))
        gateway = await DuckDbGateway.connect(str(db))
        clock = _StatementClock(gateway)
        try:
            write_unit = _build_fixture(gateway)
            await write_unit(0)  # warm the statement caches and the store
            statement_times: list[float] = []
            wall_times: list[float] = []
            for pass_index in range(1, BENCH_RUNS + 1):
                clock.reset()
                started = time.perf_counter()
                await write_unit(pass_index)
                wall_times.append((time.perf_counter() - started) * 1000.0)
                statement_times.append(clock.statement_ms)
            return sorted(statement_times), sorted(wall_times)
        finally:
            await gateway.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ingest statement-time gate: p50 per 8-chunk write unit vs the pinned ceiling."
    )
    parser.add_argument(
        "--timing-advisory",
        action="store_true",
        help="Report the timing without exit-fail (CI runners are not the reference machine).",
    )
    args = parser.parse_args(argv)
    try:
        import duckdb  # noqa: F401
    except ImportError:
        print("[ingest-writes] SKIP timing: duckdb is not installed.", file=sys.stderr)
        return 0
    import asyncio

    statement_times, wall_times = asyncio.run(_measure())
    p50_ms = statement_times[len(statement_times) // 2]
    wall_p50 = wall_times[len(wall_times) // 2]
    ceiling = load_ceiling()
    verdict = "OK" if p50_ms <= ceiling else "OVER"
    mode = "advisory" if args.timing_advisory else "check"
    print(
        f"[ingest-writes] timing ({mode}): statement-time p50 {p50_ms:.1f} ms "
        f"(runs {[round(t) for t in statement_times]}; wall p50 {wall_p50:.0f} ms) "
        f"vs pinned ceiling {ceiling} ms -> {verdict}"
    )
    if p50_ms > ceiling and not args.timing_advisory:
        print(
            "[ingest-writes] FAIL timing: the ingest write unit regressed past its pin.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
