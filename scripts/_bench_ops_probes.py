"""The in-process probe drivers behind bench_ops.py (perf-program W0-a).

Four drivers with no store dependency: the method-register load in
phrase mode (hot path #1), the 2560-dim halfvec cache codec (hot path
#9), the config + ontology load pair (hot path #10), and the
late-chunk pooling microbench (report-only; skips honestly when the
``latechunk`` extra is absent).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import corpus_kb

CODEC_DIMS = 2560
CODEC_OPS = 1000
LOAD_ITERATIONS = 10
POOL_ITERATIONS = 10
POOL_TOKENS = 512
MS_PER_S = 1000.0


def route_register_samples() -> list[float]:
    """Hot path #1: load_method_register in phrase mode (no embedder)."""
    from corpus_kb.analysis.method_register_loader import load_method_register

    config: dict[str, object] = {"embedding": {"provider": "bench-phrase-only"}}
    samples: list[float] = []
    for _ in range(LOAD_ITERATIONS):
        started = time.perf_counter()
        register = load_method_register(config)
        samples.append((time.perf_counter() - started) * MS_PER_S)
    if not register.methods:
        raise AssertionError("The method register loaded no methods.")
    return samples


def codec_samples() -> tuple[list[float], list[float]]:
    """Hot path #9: 1000 halfvec decodes and encodes at 2560 dims, timed apart.

    Decode is ``_vector_of`` (halfvec text to float list); encode is
    ``_vector_value`` (float list to halfvec literal). The round trip
    must be exact: the probe asserts the parsed list equals the source.
    """
    from corpus_kb.rag.embedder_cache import _vector_of, _vector_value

    vector = [(index % 97) / 97.0 for index in range(CODEC_DIMS)]
    literal = _vector_value(vector, False)
    row = {"vector": literal}
    decode: list[float] = []
    encode: list[float] = []
    for _ in range(CODEC_OPS):
        started = time.perf_counter()
        parsed = _vector_of(row)
        decode.append((time.perf_counter() - started) * MS_PER_S)
        started = time.perf_counter()
        rebuilt = _vector_value(parsed, False)
        encode.append((time.perf_counter() - started) * MS_PER_S)
    if len(parsed) != CODEC_DIMS or parsed != vector or rebuilt != literal:
        raise AssertionError("The halfvec codec round trip is not exact.")
    return decode, encode


def config_load_samples() -> list[float]:
    """Hot path #10: load_config() + load_ontology(packaged ontology) pairs."""
    from corpus_kb.config import load_config
    from corpus_kb.ontology import load_ontology

    ontology_path = Path(_package_dir()) / "config" / "ontology.yaml"
    samples: list[float] = []
    for _ in range(LOAD_ITERATIONS):
        started = time.perf_counter()
        load_config()
        ontology = load_ontology(ontology_path)
        samples.append((time.perf_counter() - started) * MS_PER_S)
    if not ontology.entity_types:
        raise AssertionError("The ontology loaded no entity types.")
    return samples


def _package_dir() -> str:
    """The installed corpus_kb package directory (holds config/ontology.yaml)."""
    return str(Path(corpus_kb.__file__).resolve().parent)


def latechunk_pool_samples() -> tuple[list[float], list[float]] | None:
    """Probe 7 microbench; None (with a SKIP line) when latechunk is absent.

    Normal samples pool 256-token spans of synthetic 2560-dim hidden
    states; the degraded twin pools all-zero rows, pinning the
    zero-vector no-op cost of the pooled-fallback contract.
    """
    from corpus_kb.rag.embedders.late_chunk import is_latechunk_installed
    from corpus_kb.rag.embedders.late_chunk_core import pool_token_rows

    if not is_latechunk_installed():
        print(
            "[bench-ops] SKIP latechunk pool: the latechunk extra is not installed.",
            file=sys.stderr,
        )
        return None
    rows = [
        [((token + dim) % 89) / 89.0 for dim in range(CODEC_DIMS)] for token in range(POOL_TOKENS)
    ]
    zero_rows = [[0.0] * CODEC_DIMS for _ in range(POOL_TOKENS)]
    normal: list[float] = []
    degraded: list[float] = []
    for _ in range(POOL_ITERATIONS):
        started = time.perf_counter()
        pooled = pool_token_rows(rows, 0, POOL_TOKENS // 2)
        normal.append((time.perf_counter() - started) * MS_PER_S)
        started = time.perf_counter()
        flat = pool_token_rows(zero_rows, 0, POOL_TOKENS // 2)
        degraded.append((time.perf_counter() - started) * MS_PER_S)
    if not pooled or any(value != 0.0 for value in flat):
        raise AssertionError("pool_token_rows broke its zero-vector no-op contract.")
    return normal, degraded
