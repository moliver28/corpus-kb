"""Arena file layout, the pointer file, and the epoch loaders.

Three files name one tenant's arena (design §5.1): the float32 matrix
(``epoch-<n>.f32``), the fixed-stride id index (``epoch-<n>.ids``), and
one pointer file (``pointer.json``) naming the live epoch. The pointer
publishes last, so a reader never sees half-written files. Readers of an
old epoch keep it until they close; cleanup is best effort and skips a
file another process still holds (Windows keeps such files locked).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: Arena layout names (one directory per tenant under the arena root).
ARENA_DIR_NAME = "arena"
POINTER_NAME = "pointer.json"

#: Pointer schema version; a mismatch re-derives (never fails).
POINTER_SCHEMA_VERSION = 1

F32_SUFFIX = ".f32"
IDS_SUFFIX = ".ids"
INT8_SUFFIX = ".i8"
SCALES_SUFFIX = ".scales"
TMP_SUFFIX = ".tmp"

#: Characters allowed in a tenant directory name; anything else hashes.
_SAFE_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


@dataclass(frozen=True)
class ArenaPointer:
    """What the pointer file records for one live epoch.

    ``watermark`` is the ISO string of the largest ``embedded_at`` the
    derivation saw; the catch-up probe compares it against the table's
    current maximum. ``id_stride`` is the fixed byte width of one id in
    the ids file (ids are UTF-8, space padded).
    """

    epoch: int
    rows: int
    dims: int
    model: str
    tenant_id: str
    watermark: str | None
    id_stride: int
    schema_version: int = POINTER_SCHEMA_VERSION

    def to_payload(self) -> dict[str, Any]:
        """The canonical pointer payload (sorted keys on write)."""
        return {
            "epoch": self.epoch,
            "id_stride": self.id_stride,
            "model": self.model,
            "rows": self.rows,
            "schema_version": self.schema_version,
            "tenant_id": self.tenant_id,
            "watermark": self.watermark,
            "dims": self.dims,
        }


def arena_root(db_path: str | Path) -> Path | None:
    """The arena root for one DuckDB file: ``<db dir>/arena``.

    ``None`` for ``:memory:`` (nothing to derive beside) and for a
    missing path shape. Callers treat ``None`` as "no arena; use SQL".
    """
    text = str(db_path)
    if text == ":memory:" or not text:
        return None
    return Path(text).parent / ARENA_DIR_NAME


def tenant_dir(root: Path, tenant_id: str) -> Path:
    """One tenant's directory under the arena root (hash the unsafe)."""
    name = tenant_id if set(tenant_id) <= _SAFE_CHARS and tenant_id else ""
    if not name:
        import hashlib

        name = "t-" + hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:16]
    return root / name


def epoch_files(directory: Path, epoch: int) -> tuple[Path, Path]:
    """The matrix and id file paths for one epoch number."""
    base = directory / f"epoch-{epoch}"
    return base.with_suffix(F32_SUFFIX), base.with_suffix(IDS_SUFFIX)


def int8_epoch_files(directory: Path, epoch: int) -> tuple[Path, Path]:
    """The int8 weights and scale file paths (the Wave 5 kernel's copy)."""
    base = directory / f"epoch-{epoch}"
    return base.with_suffix(INT8_SUFFIX), base.with_suffix(SCALES_SUFFIX)


def read_pointer(root: Path, tenant_id: str) -> ArenaPointer | None:
    """The live pointer, or ``None`` when absent or unreadable.

    A malformed pointer re-derives (the caller treats ``None`` as a
    miss); it never raises into a request path.
    """
    try:
        raw = (tenant_dir(root, tenant_id) / POINTER_NAME).read_text(encoding="utf-8")
        payload = json.loads(raw)
        if int(payload.get("schema_version", 0)) != POINTER_SCHEMA_VERSION:
            return None
        return ArenaPointer(
            epoch=int(payload["epoch"]),
            rows=int(payload["rows"]),
            dims=int(payload["dims"]),
            model=str(payload["model"]),
            tenant_id=str(payload["tenant_id"]),
            watermark=payload.get("watermark"),
            id_stride=int(payload["id_stride"]),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_pointer(pointer: ArenaPointer, directory: Path) -> None:
    """Publish the pointer atomically: temp file, then a replace."""
    target = directory / POINTER_NAME
    tmp = directory / (POINTER_NAME + TMP_SUFFIX)
    text = json.dumps(pointer.to_payload(), indent=2, sort_keys=True) + "\n"
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)


def load_epoch(pointer: ArenaPointer, directory: Path) -> tuple[np.ndarray, np.ndarray]:
    """Memory-map one epoch: (matrix float32 [rows, dims], ids uint8 [rows, stride])."""
    f32_path, ids_path = epoch_files(directory, pointer.epoch)
    matrix = np.memmap(f32_path, dtype=np.float32, mode="r", shape=(pointer.rows, pointer.dims))
    ids = np.memmap(ids_path, dtype=np.uint8, mode="r", shape=(pointer.rows, pointer.id_stride))
    return matrix, ids


def cleanup_old_epochs(directory: Path, live_epoch: int, keep: int = 1) -> None:
    """Delete epoch files below ``live_epoch - keep``; skip locked files.

    Best effort by contract: a file another process still mmaps stays on
    disk (a later pass removes it). A failure never reaches a caller.
    """
    floor = live_epoch - keep
    old_files: list[Path] = []
    for suffix in (F32_SUFFIX, IDS_SUFFIX, INT8_SUFFIX, SCALES_SUFFIX):
        old_files.extend(sorted(directory.glob(f"epoch-*{suffix}")))
    for path in old_files:
        stem = path.name.split(".")[0]
        try:
            epoch = int(stem.split("-")[1])
        except (IndexError, ValueError):
            continue
        if epoch < floor:
            try:
                path.unlink()
            except OSError:
                logger.debug("Arena cleanup skipped locked file %s", path.name)
