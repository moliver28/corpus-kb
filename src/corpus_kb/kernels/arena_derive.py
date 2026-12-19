"""Arena derivation: the stages that turn ``chunks_vectors`` into files.

Design §5.1 stages, one rule each:

- Select: one tenant and one model; degraded rows and rows the provenance
  join cannot reach stay out (the same predicates the SQL vector arm
  applies, so the arena holds exactly the rows that arm could return).
- Order: rows end in ``chunk_id`` order, so a row's position depends on
  the id set, never on physical storage order.
- Read: one Arrow scan (``fetch_record_batch``); the fixed-size list
  column flattens to the float32 matrix.
- Normalize: every row becomes unit length once, here (a zero row keeps
  its zero — the guard divisor is 1.0, so it scores last, like the SQL
  arm's zero flag).
- Write: matrix + ids to the new epoch files, pointer last.

Catch-up: the freshness probe counts reachable rows and reads the
``embedded_at`` maximum with the SAME predicates; any move against the
pointer says "behind", and the next vector query re-derives a fresh epoch
(which is also the compaction step — tombstones never survive a derive).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from corpus_kb.kernels.arena_files import (
    ArenaPointer,
    cleanup_old_epochs,
    epoch_files,
    int8_epoch_files,
    read_pointer,
    tenant_dir,
    write_pointer,
)
from corpus_kb.kernels.arena_scan_int8 import VARIANT, quantize_matrix, scan_available
from corpus_kb.kernels.arena_vram import VRAM_VARIANT
from corpus_kb.kernels.bindings_reader import resolve_vector_scan_binding

logger = logging.getLogger(__name__)

#: Rows per Arrow record batch during the scan.
BATCH_ROWS = 4096

#: The derivation select: same reachability as the SQL vector arm.
DERIVE_SQL = """
SELECT cv.chunk_id, cv.embedding
FROM chunks_vectors cv
JOIN chunks c ON cv.chunk_id = c.chunk_id
JOIN documents d ON c.doc_id = d.doc_id
WHERE cv.tenant_id = ? AND cv.embedding_model = ?
  AND cv.degraded = FALSE AND cv.embedding IS NOT NULL
  AND c.tombstoned_at IS NULL AND c.superseded_at IS NULL
"""

#: The freshness probe: count + watermark over the SAME predicates, so
#: every insert, delete, tombstone, or re-embed moves it against the
#: pointer. Two aggregates over one columnar join; no vector reads.
FRESHNESS_SQL = """
SELECT count(*) AS total,
       max(cv.embedded_at) AS watermark
FROM chunks_vectors cv
JOIN chunks c ON cv.chunk_id = c.chunk_id
JOIN documents d ON c.doc_id = d.doc_id
WHERE cv.tenant_id = ? AND cv.embedding_model = ?
  AND cv.degraded = FALSE AND cv.embedding IS NOT NULL
  AND c.tombstoned_at IS NULL AND c.superseded_at IS NULL
"""


class ArrowSource(Protocol):
    """The one connection surface the derivation kernel needs.

    A DuckDB connection satisfies it structurally; the kernel imports
    neither duckdb nor any storage module (the layering rule).
    """

    def execute(self, query: str, parameters: Any = None) -> Any: ...

    def to_arrow_reader(self, rows_per_batch: int) -> Any: ...

    def fetchone(self) -> Any: ...


@dataclass(frozen=True)
class DeriveReport:
    """What one derivation did (for the log line and the gate)."""

    epoch: int
    rows: int
    dims: int
    seconds: float


def derive_arena(conn: ArrowSource, root: Any, tenant_id: str, model: str) -> DeriveReport:
    """Derive the arena for (tenant, model) and publish a new epoch.

    Runs synchronously on the caller's connection (the gateway's sync
    executor owns the threading contract). Deterministic: the same table
    content produces byte-identical matrix and id files (the epoch number
    is the only stateful output).
    """
    started = time.monotonic()
    directory = tenant_dir(root, tenant_id)
    directory.mkdir(parents=True, exist_ok=True)
    previous_pointer = read_pointer(root, tenant_id)
    previous = previous_pointer.epoch if previous_pointer is not None else 0

    conn.execute(DERIVE_SQL, [tenant_id, model])
    # ``to_arrow_reader`` is the current DuckDB name for the Arrow batch
    # scan (``fetch_record_batch`` deprecation, duckdb 1.5); the batches
    # semantics are the design §5.1 Read stage either way.
    table = conn.to_arrow_reader(BATCH_ROWS).read_all()
    ids: list[str] = []
    matrix = np.zeros((0, 0), dtype=np.float32)
    dims = 0
    if table.num_rows > 0:
        table = table.combine_chunks()
        vectors = table.column("embedding").chunk(0)
        dims = int(vectors.type.list_size)
        matrix = np.asarray(
            vectors.flatten().to_numpy(zero_copy_only=False), dtype=np.float32
        ).reshape(table.num_rows, dims)
        ids = list(table.column("chunk_id").to_pylist())

    order = np.argsort(np.asarray(ids, dtype=object), kind="stable")
    ids_sorted = [ids[index] for index in order]
    matrix = matrix[order]
    if matrix.size:
        norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))[:, None]
        norms[norms == 0.0] = 1.0
        matrix = matrix / norms

    encoded = [chunk_id.encode("utf-8") for chunk_id in ids_sorted]
    stride = max((len(item) for item in encoded), default=1)
    id_buf = np.full((len(encoded), stride), 32, dtype=np.uint8)
    for row_index, item in enumerate(encoded):
        id_buf[row_index, : len(item)] = np.frombuffer(item, dtype=np.uint8)

    epoch = previous + 1
    f32_path, ids_path = epoch_files(directory, epoch)
    f32_tmp = Path(str(f32_path) + ".tmp")
    ids_tmp = Path(str(ids_path) + ".tmp")
    matrix.tofile(f32_tmp)
    id_buf.tofile(ids_tmp)
    f32_tmp.replace(f32_path)
    ids_tmp.replace(ids_path)
    _maybe_write_int8_copy(matrix, directory, epoch)
    write_pointer(
        ArenaPointer(
            epoch=epoch,
            rows=int(matrix.shape[0]),
            dims=dims,
            model=model,
            tenant_id=tenant_id,
            watermark=_probe_watermark(conn, tenant_id, model),
            id_stride=int(stride),
        ),
        directory,
    )
    cleanup_old_epochs(directory, epoch)
    return DeriveReport(
        epoch=epoch,
        rows=int(matrix.shape[0]),
        dims=dims,
        seconds=time.monotonic() - started,
    )


def _maybe_write_int8_copy(matrix: np.ndarray, directory: Path, epoch: int) -> bool:
    """Write the int8 kernel copy when the recorded binding names it.

    The copy is a derived artifact beside the float32 epoch: a crash
    loses nothing, and a machine without the recorded win never pays the
    quantize cost. Both compiled arms consume it (the numba GEMV reads
    the files; the VRAM residency uploads them), so the VRAM variant
    lands it without numba — the quantize is numpy-only. Returns whether
    the files landed.
    """
    if matrix.size == 0:
        return False
    binding = resolve_vector_scan_binding()
    if binding.variant not in (VARIANT, VRAM_VARIANT):
        return False
    if binding.variant == VARIANT and not scan_available():
        return False
    weights, scales = quantize_matrix(matrix)
    i8_path, scales_path = int8_epoch_files(directory, epoch)
    i8_tmp = Path(str(i8_path) + ".tmp")
    scales_tmp = Path(str(scales_path) + ".tmp")
    weights.tofile(i8_tmp)
    scales.tofile(scales_tmp)
    i8_tmp.replace(i8_path)
    scales_tmp.replace(scales_path)
    return True


def catch_up_status(
    pointer: ArenaPointer, model: str, probe_total: int, probe_watermark: str | None
) -> str:
    """Compare the pointer against the freshness probe.

    ``fresh`` when the model matches and both the row count and the
    watermark agree; ``stale-model`` on a model switch; ``behind`` when
    the table moved (inserts, deletes, tombstones, or re-embeds).
    """
    if pointer.model != model:
        return "stale-model"
    if pointer.rows != probe_total or pointer.watermark != probe_watermark:
        return "behind"
    return "fresh"


def verify_arena(pointer: ArenaPointer, root: Any, table_ids: list[str]) -> bool:
    """Full verify: row count and the id set against the table.

    Reads the ids file back and compares the stored id list with the
    caller's sorted list — the design's verify step (row count and an id
    checksum against the table).
    """
    if pointer.rows != len(table_ids):
        return False
    _, ids_path = epoch_files(tenant_dir(root, pointer.tenant_id), pointer.epoch)
    raw = ids_path.read_bytes()
    stride = pointer.id_stride
    stored = [
        raw[index * stride : (index + 1) * stride].decode("utf-8").rstrip(" ")
        for index in range(pointer.rows)
    ]
    return stored == sorted(table_ids)


def _probe_watermark(conn: ArrowSource, tenant_id: str, model: str) -> str | None:
    """The ISO watermark recorded with the epoch (None on an empty table)."""
    conn.execute(FRESHNESS_SQL, [tenant_id, model])
    row = conn.fetchone()
    value = row[1] if row else None
    return value.isoformat() if value is not None else None
