"""The delta file plane: canonical names, meta IO, and the reader maps.

One tenant's write-side files (latency pass Wave 1c) live beside the
epoch files: ``delta.f32``, ``delta.ids``, and ``delta.meta.json``.
Writes run data first and publish the meta last through a temp-file
replace. The same table content produces the same delta bytes
(deterministic install rules D1-D10); a malformed meta never raises —
the catch-up rebuilds the delta from ``chunks_vectors``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from corpus_kb.kernels.arena_files import ArenaPointer, epoch_files, tenant_dir

DELTA_F32 = "delta.f32"
DELTA_IDS = "delta.ids"
DELTA_META = "delta.meta.json"
TMP_SUFFIX = ".tmp"
DELTA_SCHEMA_VERSION = 1

#: Rows the delta grows by when the mapped capacity runs out.
GROW_ROWS = 1024

#: Default id stride for a delta without a base epoch (engine chunk ids
#: are 36-character UUIDs). A longer id is rejected, never truncated.
DEFAULT_ID_STRIDE = 36

#: One reentrant lock guards every delta map in this process: writers
#: resize files under it, readers score the delta under it. The base
#: epoch files are immutable, so the big BLAS product stays outside.
_registry_lock = threading.RLock()


def delta_lock() -> threading.RLock:
    """The one delta lock (readers score the delta under it)."""
    return _registry_lock


@dataclass(frozen=True)
class DeltaMeta:
    """The committed delta state (the only file a restart trusts)."""

    tenant_id: str
    model: str
    dims: int
    id_stride: int
    base_epoch: int
    rows: int
    capacity: int
    tombstone_ids: tuple[str, ...]
    tombstone_rows: tuple[int, ...]
    verified_total: int = 0
    verified_watermark: str | None = None
    schema_version: int = DELTA_SCHEMA_VERSION

    def to_payload(self) -> dict[str, Any]:
        """Canonical payload (sorted keys on write)."""
        return {
            "base_epoch": self.base_epoch,
            "capacity": self.capacity,
            "dims": self.dims,
            "id_stride": self.id_stride,
            "model": self.model,
            "rows": self.rows,
            "schema_version": self.schema_version,
            "tenant_id": self.tenant_id,
            "tombstone_ids": list(self.tombstone_ids),
            "tombstone_rows": list(self.tombstone_rows),
            "verified_total": self.verified_total,
            "verified_watermark": self.verified_watermark,
        }


def read_delta_meta(directory: Path) -> DeltaMeta | None:
    """The committed delta meta, or ``None`` when absent or malformed."""
    try:
        payload = json.loads((directory / DELTA_META).read_text(encoding="utf-8"))
        if int(payload.get("schema_version", 0)) != DELTA_SCHEMA_VERSION:
            return None
        return DeltaMeta(
            tenant_id=str(payload["tenant_id"]),
            model=str(payload["model"]),
            dims=int(payload["dims"]),
            id_stride=int(payload["id_stride"]),
            base_epoch=int(payload["base_epoch"]),
            rows=int(payload["rows"]),
            capacity=int(payload["capacity"]),
            tombstone_ids=tuple(str(item) for item in payload.get("tombstone_ids", [])),
            tombstone_rows=tuple(int(item) for item in payload.get("tombstone_rows", [])),
            verified_total=int(payload.get("verified_total", 0)),
            verified_watermark=payload.get("verified_watermark"),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_delta_meta(meta: DeltaMeta, directory: Path) -> None:
    """Publish the meta atomically: temp file, then a replace."""
    tmp = directory / (DELTA_META + TMP_SUFFIX)
    text = json.dumps(meta.to_payload(), indent=2, sort_keys=True) + "\n"
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(directory / DELTA_META)


def init_delta_files(directory: Path, meta: DeltaMeta) -> None:
    """Create (or re-create) empty capacity-sized delta files."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, item_bytes in ((DELTA_F32, 4 * meta.dims), (DELTA_IDS, meta.id_stride)):
        with (directory / name).open("wb") as handle:
            handle.truncate(meta.capacity * item_bytes)
    write_delta_meta(meta, directory)


def normalize_vector(vector: np.ndarray) -> np.ndarray:
    """One unit-length row; a zero row keeps its zero (divisor 1.0)."""
    values = np.asarray(vector, dtype=np.float32)
    norm = float(np.sqrt(np.dot(values, values)))
    return values / (norm or 1.0)


def close_map(view: Any) -> None:
    """Release one mapping (Windows locks need the close)."""
    mmap = getattr(view, "_mmap", None)
    if mmap is not None:
        mmap.close()


def decode_base_rows(pointer: ArenaPointer | None, directory: Path) -> dict[str, int]:
    """The epoch's id-to-row map, read straight from the ids file."""
    if pointer is None or pointer.rows == 0:
        return {}
    _, ids_path = epoch_files(directory, pointer.epoch)
    raw = ids_path.read_bytes()[: pointer.rows * pointer.id_stride]
    ids = np.frombuffer(raw, dtype=np.uint8).reshape(pointer.rows, pointer.id_stride)
    decoded = (bytes(row).decode("utf-8").rstrip(" ") for row in ids)
    return {chunk_id: index for index, chunk_id in enumerate(decoded)}


class _DeltaMaps:
    """The mapped delta files for one tenant (valid under the lock)."""

    def __init__(self, directory: Path, meta: DeltaMeta) -> None:
        self.matrix = np.memmap(
            directory / DELTA_F32, dtype=np.float32, mode="r", shape=(meta.capacity, meta.dims)
        )
        self.ids = np.memmap(
            directory / DELTA_IDS,
            dtype=np.uint8,
            mode="r",
            shape=(meta.capacity, meta.id_stride),
        )

    def close(self) -> None:
        """Release both mappings (Windows locks need the close)."""
        close_map(self.matrix)
        close_map(self.ids)


class DeltaView:
    """A validated delta slice for one query (meta + mapped files)."""

    def __init__(self, maps: _DeltaMaps, meta: DeltaMeta) -> None:
        self._maps = maps
        self.rows = meta.rows
        self.tombstone_ids = set(meta.tombstone_ids)
        self.tombstone_rows = set(meta.tombstone_rows)

    def scores(self, unit_query: np.ndarray) -> np.ndarray:
        """Dot products for every committed delta row (call under the lock)."""
        block = np.asarray(self._maps.matrix[: self.rows], dtype=np.float32)
        return block @ unit_query

    def id_at(self, row: int) -> str:
        """One padded delta id, decoded (call under the lock)."""
        return bytes(self._maps.ids[row]).decode("utf-8").rstrip(" ")


#: Reader maps per directory, stamped with the mapped capacity.
_delta_maps: dict[str, tuple[int, _DeltaMaps]] = {}
_view_closers: dict[str, Callable[[], None]] = {}


def register_view_closer(key: str, closer: Callable[[], None]) -> None:
    """Record the hook that closes one tenant's reader maps."""
    _view_closers[key] = closer


def forget_delta_view(key: str) -> None:
    """Close and drop one tenant's cached reader maps (writer-side hook)."""
    closer = _view_closers.get(key)
    if closer is not None:
        closer()


def delta_view(root: Any, pointer: ArenaPointer) -> DeltaView | None:
    """The delta slice for this pointer, or ``None`` when unusable.

    Validation is by pointer identity (epoch, model, dims): a delta
    from another epoch returns ``None`` and its maps close, so the
    compaction reset never meets a Windows lock.
    """
    directory = tenant_dir(root, pointer.tenant_id)
    meta = read_delta_meta(directory)
    if meta is None:
        return None
    stale = (
        meta.base_epoch != pointer.epoch or meta.model != pointer.model or meta.dims != pointer.dims
    )
    key = str(directory)
    cached = _delta_maps.get(key)
    if stale:
        if cached is not None:
            cached[1].close()
            _delta_maps.pop(key, None)
        return None
    if cached is None or cached[0] != meta.capacity:
        if cached is not None:
            cached[1].close()
        maps = _DeltaMaps(directory, meta)
        _delta_maps[key] = (meta.capacity, maps)
        register_view_closer(key, make_view_closer(key))
    return DeltaView(_delta_maps[key][1], meta)


def make_view_closer(key: str) -> Callable[[], None]:
    """The closer one tenant's search side holds (runs under the lock)."""

    def closer() -> None:
        with _registry_lock:
            cached = _delta_maps.pop(key, None)
        if cached is not None:
            cached[1].close()

    return closer


def forget_all_delta_views() -> None:
    """Close every tenant's reader maps (the test suite uses it)."""
    for key in list(_delta_maps):
        forget_delta_view(key)
