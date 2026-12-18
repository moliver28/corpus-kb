"""The delta writer: mapped appends at under 0.1 ms a vector (p50).

One writer owns one tenant's delta for this process (latency pass Wave
1c). ``absorb`` lands a vector idempotently: equal content already live
is skipped, new content tombstones the old row and appends a fresh one,
so a re-embed or a retried batch cannot duplicate. A crash between the
data write and the meta write loses only rows the catch-up re-appends —
``chunks_vectors`` stays the source of truth.

All public methods take the delta lock from ``arena_delta``: the writer
resizes files under it, and the search side scores the delta under it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from corpus_kb.kernels.arena_delta import (
    DELTA_F32,
    DELTA_IDS,
    GROW_ROWS,
    DeltaMeta,
    close_map,
    decode_base_rows,
    delta_lock,
    forget_delta_view,
    normalize_vector,
    write_delta_meta,
)
from corpus_kb.kernels.arena_files import ArenaPointer, epoch_files, read_pointer

APPEND = "appended"
SKIP = "skipped"
REJECT = "rejected"


class ArenaDeltaWriter:
    """One tenant's mapped delta: appends, tombstones, and idempotence."""

    def __init__(self, directory: Path, meta: DeltaMeta) -> None:
        self._directory = directory
        self._meta = meta
        self._matrix = self._map_f32()
        self._ids = self._map_ids()
        self._tombstone_ids: set[str] = set(meta.tombstone_ids)
        self._tombstone_rows: set[int] = set(meta.tombstone_rows)
        self._index: dict[str, int] = {}
        for row in range(meta.rows):
            if row not in self._tombstone_rows:
                self._index[self._id_at(row)] = row
        self._base_rows: dict[str, int] | None = None
        self._base_matrix: Any = None

    def absorb(self, chunk_id: str, vector: np.ndarray) -> str:
        """Land one vector; idempotent by id and content.

        Returns ``appended``, ``skipped`` (equal content already live),
        or ``rejected`` (dimension or stride mismatch). A live id with
        new content is tombstoned, then appended at a fresh row.
        """
        normed = normalize_vector(vector)
        with delta_lock():
            if normed.shape[0] != self._meta.dims or normed.shape[0] == 0:
                return REJECT
            encoded = chunk_id.encode("utf-8")
            if len(encoded) > self._meta.id_stride:
                return REJECT
            row = self._index.get(chunk_id)
            if row is not None and np.array_equal(self._matrix[row], normed):
                return SKIP
            if row is None and self._base_row_equal(chunk_id, normed):
                self._tombstone_ids.discard(chunk_id)
                return SKIP
            if row is not None:
                self._tombstone_row(row)
            if chunk_id in self._base_rows_map():
                self._tombstone_ids.add(chunk_id)
            self._append(chunk_id, encoded, normed)
            return APPEND

    def tombstone(self, chunk_ids: list[str]) -> int:
        """Hide live rows for these ids; returns how many rows were hid."""
        hid = 0
        with delta_lock():
            for chunk_id in chunk_ids:
                row = self._index.pop(chunk_id, None)
                if row is not None:
                    self._tombstone_rows.add(row)
                    hid += 1
                elif chunk_id in self._base_rows_map():
                    self._tombstone_ids.add(chunk_id)
                    hid += 1
            self._flush()
        return hid

    def flush(self, verified_total: int, verified_watermark: str | None) -> None:
        """Commit rows and record the freshness pair the probe saw."""
        with delta_lock():
            self._meta = replace(
                self._meta,
                verified_total=verified_total,
                verified_watermark=verified_watermark,
            )
            self._flush()

    def commit(self) -> None:
        """Persist rows and tombstones (the batch-end flush)."""
        with delta_lock():
            self._flush()

    def live_total(self, pointer: ArenaPointer) -> int:
        """Live rows the arena serves: the base minus holes, plus delta."""
        with delta_lock():
            return pointer.rows - len(self._tombstone_ids) + len(self._index)

    def live_ids(self) -> set[str]:
        """Every id the arena serves live (base minus holes, plus delta)."""
        with delta_lock():
            live = set(self._base_rows_map()) - self._tombstone_ids
            live.update(self._index)
            return live

    def tombstone_count(self) -> int:
        """Hidden rows: tombstoned base ids plus tombstoned delta rows."""
        with delta_lock():
            return len(self._tombstone_ids) + len(self._tombstone_rows)

    @property
    def rows(self) -> int:
        """Committed delta rows."""
        with delta_lock():
            return self._meta.rows

    def close(self) -> None:
        """Flush and release the maps (tests and epoch switches use it)."""
        with delta_lock():
            self._flush()
            close_map(self._matrix)
            close_map(self._ids)

    def _flush(self) -> None:
        self._meta = replace(
            self._meta,
            tombstone_ids=tuple(sorted(self._tombstone_ids)),
            tombstone_rows=tuple(sorted(self._tombstone_rows)),
        )
        write_delta_meta(self._meta, self._directory)

    def _append(self, chunk_id: str, encoded: bytes, normed: np.ndarray) -> None:
        if self._meta.rows >= self._meta.capacity:
            self._grow(self._meta.capacity + GROW_ROWS)
        row = self._meta.rows
        self._matrix[row] = normed
        self._ids[row] = 32
        self._ids[row, : len(encoded)] = np.frombuffer(encoded, dtype=np.uint8)
        self._meta = replace(self._meta, rows=row + 1)
        self._index[chunk_id] = row

    def _tombstone_row(self, row: int) -> None:
        self._tombstone_rows.add(row)
        self._index.pop(self._id_at(row), None)

    def _grow(self, capacity: int) -> None:
        """Resize both files; every map in this process closes first."""
        forget_delta_view(str(self._directory))
        close_map(self._matrix)
        close_map(self._ids)
        widths = ((DELTA_F32, 4 * self._meta.dims), (DELTA_IDS, self._meta.id_stride))
        for name, item_bytes in widths:
            with (self._directory / name).open("r+b") as handle:
                handle.truncate(capacity * item_bytes)
        self._meta = replace(self._meta, capacity=capacity)
        self._matrix = self._map_f32()
        self._ids = self._map_ids()

    def _map_f32(self) -> Any:
        return np.memmap(
            self._directory / DELTA_F32,
            dtype=np.float32,
            mode="r+",
            shape=(self._meta.capacity, self._meta.dims),
        )

    def _map_ids(self) -> Any:
        return np.memmap(
            self._directory / DELTA_IDS,
            dtype=np.uint8,
            mode="r+",
            shape=(self._meta.capacity, self._meta.id_stride),
        )

    def _id_at(self, row: int) -> str:
        return bytes(self._ids[row]).decode("utf-8").rstrip(" ")

    def _live_pointer(self) -> ArenaPointer | None:
        """The pointer only when it still names this writer's epoch."""
        pointer = read_pointer(self._directory.parent, self._meta.tenant_id)
        if pointer is None or pointer.epoch != self._meta.base_epoch:
            return None
        return pointer

    def _base_rows_map(self) -> dict[str, int]:
        """The live epoch's id-to-row map, decoded once per writer."""
        if self._base_rows is None:
            self._base_rows = decode_base_rows(self._live_pointer(), self._directory)
        return self._base_rows

    def _base_row_equal(self, chunk_id: str, normed: np.ndarray) -> bool:
        """True when the base epoch holds this id with equal content."""
        pointer = self._live_pointer()
        if pointer is None:
            return False
        row = self._base_rows_map().get(chunk_id)
        if row is None:
            return False
        return bool(np.allclose(self._base_matrix_map(pointer)[row], normed, rtol=1e-5, atol=1e-7))

    def _base_matrix_map(self, pointer: ArenaPointer) -> Any:
        """The base matrix map, opened once and cached per writer."""
        if self._base_matrix is None:
            f32_path, _ = epoch_files(self._directory, pointer.epoch)
            self._base_matrix = np.memmap(
                f32_path, dtype=np.float32, mode="r", shape=(pointer.rows, pointer.dims)
            )
        return self._base_matrix
