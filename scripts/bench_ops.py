"""The per-op bench harness (perf-program W0-a, report-only).

Seven probes over scratch DuckDB stores print one JSON line of p50s:

1. ``bench_ops_route_register_load_p50_ms`` — method-register load, phrase mode.
2. ``bench_ops_duckdb_chunk_write_p50_ms`` — 32-chunk write, new + update pass.
3. ``bench_ops_duckdb_entrel_write_p50_ms`` — ingest store 500 entities + relations.
4. ``bench_ops_graph_batch_p50_ms`` — graph batch add 500 + 500 (PG variant skipped
   without a PG service).
5. ``bench_ops_embed_cache_decode_p50_ms`` / ``..._encode_...`` — 2560-dim halfvec
   codec, 1000 ops each.
6. ``bench_ops_config_load_p50_ms`` — config + ontology, 10 loads.
7. ``bench_ops_latechunk_pool_p50_ms`` — pooling microbench (the torch
   span pooler, W2-c), skips honestly without the ``latechunk`` extra.

Report-only extras: the screen stage split (load / convert / solve under
``CORPUS_KB_BENCH_STAGES``), the pure-Python pooling reference
(``..._python_ref_...``, the pre-W2-c stage) and the degraded pooling twin,
and the observed ``embedding_mode`` of one degraded bench ingest. Ollama
down is the designed degraded path. ``--check`` (the W0-b gate) exits 1
over any ``bench_ops_*`` ceiling; exact equality passes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bench_latency_paths import (  # noqa: E402
    MATRIX_DIMS,
    MATRIX_DOCS,
    MATRIX_SEED,
    _doc_text,
)
from _bench_matrix_seed import seed_matrix  # noqa: E402
from _bench_ops_duckdb import (  # noqa: E402
    chunk_write_samples,
    entrel_write_samples,
    graph_batch_samples,
)
from _bench_ops_probes import (  # noqa: E402
    codec_samples,
    config_load_samples,
    latechunk_pool_samples,
    route_register_samples,
)
from bench_latency import (  # noqa: E402
    DEAD_OLLAMA_HOST,
    _migrated_scratch,
    check_against_ceilings,
    load_ceilings,
    percentile,
)
from corpus_kb.storage.connect import open_store  # noqa: E402

BASELINE_KEYS = (
    "bench_ops_route_register_load_p50_ms",
    "bench_ops_duckdb_chunk_write_p50_ms",
    "bench_ops_duckdb_entrel_write_p50_ms",
    "bench_ops_graph_batch_p50_ms",
    "bench_ops_embed_cache_decode_p50_ms",
    "bench_ops_embed_cache_encode_p50_ms",
    "bench_ops_config_load_p50_ms",
)
DEFAULT_ITERATIONS = 5
# The windows CI runner's temp FS makes the DuckDB write-path probes
# pathologically slow (94+ minutes with no probe completing). The CI job
# sets this env there; the leg then reports the in-process probes only
# and nulls every store-backed key with a typed SKIP line (honest skip,
# the same semantics as the offline P1 path in bench_latency).
SKIP_DUCKDB_ENV = "CORPUS_KB_BENCH_OPS_SKIP_DUCKDB"


async def screen_stage_split() -> dict[str, float]:
    """Report-only: one 10k ``duplicates_screen`` under the stage hook.

    The split (load / convert / solve) answers where the P3 screen
    seconds go; the gated ceiling stays ``bench_matrix_op_p50_s``.
    """
    from corpus_kb.analysis import vectors
    from corpus_kb.tools.vector_screen_tools import duplicates_screen

    os.environ["CORPUS_KB_BENCH_STAGES"] = "1"
    with tempfile.TemporaryDirectory(prefix="bench-ops-screen-") as tmp:
        store = await open_store(_migrated_scratch(Path(tmp)))
        try:
            tenant = str(uuid.uuid4())
            await seed_matrix(store, tenant, MATRIX_DOCS, MATRIX_DIMS, MATRIX_SEED)
            vectors.bench_stages_reset()
            started = time.perf_counter()
            envelope = await duplicates_screen(store, tenant_id=tenant)
            wall = time.perf_counter() - started
        finally:
            await store.close()
    if str(envelope.get("status")) != "success":
        raise AssertionError(f"duplicates_screen returned {envelope.get('status')}")
    stages = dict(vectors.BENCH_STAGES)
    stages["wall_s"] = wall
    return stages


async def embedding_mode_observed() -> str:
    """Scout A risk 4: the ``embedding_mode`` one degraded bench ingest records."""
    from corpus_kb.tools.ingest_common import ingest_text

    with tempfile.TemporaryDirectory(prefix="bench-ops-mode-") as tmp:
        store = await open_store(_migrated_scratch(Path(tmp)))
        try:
            envelope = await ingest_text(
                _doc_text(0), store, "text", None, source="bench-ops/mode.txt"
            )
        finally:
            await store.close()
    mode = envelope.get("embedding_mode")
    if not mode:
        raise AssertionError(f"The ingest envelope carries no embedding_mode: {envelope}")
    return str(mode)


async def measure(iterations: int) -> dict[str, Any]:
    """Run every probe; return the p50s keyed by the baseline keys plus extras."""
    measured: dict[str, Any] = {}
    skip_duckdb = os.environ.get(SKIP_DUCKDB_ENV) == "1"
    measured["bench_ops_route_register_load_p50_ms"] = percentile(route_register_samples(), 50)
    if skip_duckdb:
        print(
            "[bench-ops] SKIP duckdb probes: the runner temp FS runs the write-path "
            "probes pathologically slow; the in-process probes still report.",
            file=sys.stderr,
        )
        measured["bench_ops_duckdb_chunk_write_p50_ms"] = None
        measured["bench_ops_duckdb_entrel_write_p50_ms"] = None
        measured["bench_ops_graph_batch_p50_ms"] = None
    else:
        measured["bench_ops_duckdb_chunk_write_p50_ms"] = percentile(
            await chunk_write_samples(iterations), 50
        )
        measured["bench_ops_duckdb_entrel_write_p50_ms"] = percentile(
            await entrel_write_samples(iterations), 50
        )
        measured["bench_ops_graph_batch_p50_ms"] = percentile(
            await graph_batch_samples(iterations), 50
        )
    print(
        "[bench-ops] SKIP graph batch PG variant: no PG service on the bench runner.",
        file=sys.stderr,
    )
    measured["bench_ops_graph_batch_pg_p50_ms"] = None
    decode, encode = codec_samples()
    measured["bench_ops_embed_cache_decode_p50_ms"] = percentile(decode, 50)
    measured["bench_ops_embed_cache_encode_p50_ms"] = percentile(encode, 50)
    measured["bench_ops_config_load_p50_ms"] = percentile(config_load_samples(), 50)
    pool = latechunk_pool_samples()
    measured["bench_ops_latechunk_pool_p50_ms"] = None if pool is None else percentile(pool[2], 50)
    measured["bench_ops_latechunk_pool_python_ref_p50_ms"] = (
        None if pool is None else percentile(pool[0], 50)
    )
    measured["bench_ops_latechunk_pool_degraded_p50_ms"] = (
        None if pool is None else percentile(pool[1], 50)
    )
    if skip_duckdb:
        measured["bench_ops_embedding_mode_observed"] = None
        measured["screen_stage_split_s"] = None
    else:
        measured["bench_ops_embedding_mode_observed"] = await embedding_mode_observed()
        measured["screen_stage_split_s"] = await screen_stage_split()
    return measured


def main(argv: list[str] | None = None) -> int:
    """Parse flags, measure, print one JSON line, gate on ``--check``."""
    parser = argparse.ArgumentParser(
        description="Measure the seven per-op probes and check p50 ceilings."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit 1 when any measured p50 sits over its quality-baselines ceiling.",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Print the measured p50s as one JSON line (the default action).",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=DEFAULT_ITERATIONS,
        help=f"Samples per write-path probe (default {DEFAULT_ITERATIONS}; floor 1).",
    )
    args = parser.parse_args(argv)
    # The probes must see a dead Ollama host only INSIDE the measurement: a
    # permanent setdefault leaks the env var to the rest of the process, and
    # an in-process caller (the tests) would poison the cached conftest
    # requires_ollama probe for every later test in the session.
    saved_ollama_host = os.environ.get("CORPUS_KB_OLLAMA_HOST")
    if saved_ollama_host is None:
        os.environ["CORPUS_KB_OLLAMA_HOST"] = DEAD_OLLAMA_HOST
    try:
        iterations = max(1, args.iterations)
        measured = asyncio.run(measure(iterations))
    finally:
        if saved_ollama_host is None:
            os.environ.pop("CORPUS_KB_OLLAMA_HOST", None)
        else:
            os.environ["CORPUS_KB_OLLAMA_HOST"] = saved_ollama_host
    print(json.dumps(measured, sort_keys=True))
    if not args.check:
        return 0
    try:
        ceilings = load_ceilings(BASELINE_KEYS)
    except KeyError as exc:
        print(f"bench-ops gate cannot run: {exc.args[0]}", file=sys.stderr)
        return 1
    violations = check_against_ceilings(measured, ceilings)
    for line in violations:
        print(line, file=sys.stderr)
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
