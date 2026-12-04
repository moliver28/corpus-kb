"""Read-only vector-space loading for the analysis ops (AMR program).

ONE accessor for every vector-space method (screens, neighbors,
centroids, clusters, the NLI candidate prefilter): the tenant's stored
chunk embeddings as a single float32 matrix. The read reuses the
classification family's storage path (same SQL shape, tenant GUC,
keyset batches) and never writes.

Contract:

- ids ascend by chunk_id (re-sorted here, so any read source is safe);
- ONE dimension per corpus: mixed dimensions raise ``ValidationError``
  before any numpy math can broadcast-fail (the AMR failure-path rule);
- zero and near-zero vectors are EXCLUDED — a zero vector has no
  direction, so cosine similarity is undefined for it — and the honest
  count rides the result.

The numeric pin: BLAS thread counts change floating-point summation
order, so the matrix math in this family runs under
:func:`pin_numeric_threads` (one thread when threadpoolctl is present,
unpinned when the optional helper is absent).

The dtype pin (perf-program W2-b): stored vectors are float32 at rest,
so the loader builds its matrix in one float32 pass and never upcasts.
The screens normalize and scan that matrix in float32. The numeric
change carries the program's documented 4-decimal value tolerance;
sort order and cutoff rules are unchanged.

The stage hook (perf-program W0-a, report-only): when env
``CORPUS_KB_BENCH_STAGES=1``, the loader and the screen ops record
cumulative stage wall seconds into :data:`BENCH_STAGES` for the
``bench_ops`` probe to read. Stage boundaries: ``load_s`` is the stored
read, ``convert_s`` is the numpy matrix build, ``solve_s`` is the
screen's unit-normalize plus blocked similarity scan (recorded by
``tools.vector_screen_tools``). Unset, the hook writes nothing and no
result changes.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.classification.engine import StoredVector, read_stored_vectors
from corpus_kb.errors import ValidationError

__all__ = [
    "BENCH_STAGES",
    "VectorSpace",
    "bench_stage",
    "bench_stages_reset",
    "load_tenant_vectors",
    "load_tenant_vectors_with_texts",
    "pin_numeric_threads",
    "unit_rows",
]

# At or below this norm a vector is treated as zero (excluded, counted).
# Pinned constant: the exclusion must not move between runs.
ZERO_NORM_EPS = 1e-12

# The bench stage dict (report-only; see the module docstring). Keys end
# in ``_s`` and hold cumulative wall seconds per stage.
BENCH_STAGES: dict[str, float] = {}
BENCH_ENV_VAR = "CORPUS_KB_BENCH_STAGES"


def bench_enabled() -> bool:
    """True when the bench stage hook is armed for this process."""
    return os.environ.get(BENCH_ENV_VAR) == "1"


def bench_stages_reset() -> None:
    """Clear the stage dict (the probe calls this before a measured run)."""
    BENCH_STAGES.clear()


@contextmanager
def bench_stage(name: str) -> Iterator[None]:
    """Accumulate the block's wall seconds into ``BENCH_STAGES[name]``.

    Inert unless ``CORPUS_KB_BENCH_STAGES=1``: unset, the block runs with
    no timing and no dict writes.
    """
    if not bench_enabled():
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        BENCH_STAGES[name] = BENCH_STAGES.get(name, 0.0) + time.perf_counter() - started


@dataclass(frozen=True)
class VectorSpace:
    """The tenant's embedded chunks: ids plus one aligned float32 matrix."""

    ids: list[str]
    matrix: np.ndarray  # shape (n, d), float32; row i is ids[i]
    excluded_zero_count: int


async def _read_stored(pg_pool: asyncpg.Pool, tenant_id: str) -> list[StoredVector]:
    """The storage seam (tests substitute fakes here).

    Delegates to the classification family's reader: tenant-scoped,
    keyset-paginated, ordered by chunk id, NULL embeddings excluded.
    """
    return await read_stored_vectors(pg_pool, tenant_id)


async def load_tenant_vectors(
    pg_pool: asyncpg.Pool,
    tenant_id: str,
    config: dict[str, object] | None = None,
) -> VectorSpace:
    """Load one tenant's vectors as ids + matrix; validate the space.

    Raises ``ValidationError`` when stored embeddings mix dimensions.
    ``config`` is accepted for handler symmetry and reserved for future
    governance knobs; the loader reads no keys today.
    """
    space, _texts = await load_tenant_vectors_with_texts(pg_pool, tenant_id, config)
    return space


async def load_tenant_vectors_with_texts(
    pg_pool: asyncpg.Pool,
    tenant_id: str,
    config: dict[str, object] | None = None,
) -> tuple[VectorSpace, dict[str, str]]:
    """The loader above plus one text map (chunk text by kept id).

    The NLI family needs the chunk text as its premise; the vector math
    does not. ONE read, ONE validation path — the text map covers the
    kept (non-zero) ids exactly, so a row filtered from the matrix can
    never resurface as a premise.
    """
    with bench_stage("load_s"):
        stored = await _read_stored(pg_pool, tenant_id)
    triples: list[tuple[str, str, np.ndarray]] = []
    dims: set[int] = set()
    with bench_stage("convert_s"):
        for item in stored:
            row = np.asarray(item.vector).reshape(-1)
            dims.add(int(row.shape[0]))
            triples.append((str(item.chunk_id), str(item.text), row))
        if len(dims) > 1:
            low = sorted(dims)
            raise ValidationError(
                f"Chunk vectors use mixed dimensions: {low[0]} and {low[1]} (and maybe more).",
            )
        triples.sort(key=lambda entry: entry[0])
        ids = [chunk_id for chunk_id, _text, _row in triples]
        excluded = 0
        if triples:
            # ONE conversion pass (W2-b): the stored rows are float32 at
            # rest, so the matrix build never upcasts them to float64.
            matrix = np.asarray([row for _chunk_id, _text, row in triples], dtype=np.float32)
            keep = np.linalg.norm(matrix, axis=1) > ZERO_NORM_EPS
            excluded = int(np.count_nonzero(~keep))
            matrix = matrix[keep]
            ids = []
            texts: dict[str, str] = {}
            for (chunk_id, text, _row), is_kept in zip(triples, keep.tolist(), strict=True):
                if is_kept:
                    ids.append(chunk_id)
                    texts[chunk_id] = text
        else:
            matrix = np.zeros((0, 0), dtype=np.float32)
            texts = {}
    return VectorSpace(ids=ids, matrix=matrix, excluded_zero_count=excluded), texts


def unit_rows(matrix: np.ndarray) -> np.ndarray:
    """Row-normalize to unit length; zero rows stay zero (never NaN).

    The dtype is preserved: float32 in, float32 out (the W2-b pin).
    """
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    safe = np.where(norms == 0.0, 1.0, norms)
    return matrix / safe


@contextmanager
def pin_numeric_threads() -> Iterator[None]:
    """Pin BLAS to one thread when threadpoolctl is available (lazy)."""
    try:
        from threadpoolctl import threadpool_limits
    except ImportError:
        yield
        return
    with threadpool_limits(limits=1):
        yield
