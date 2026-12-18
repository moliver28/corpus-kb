"""The per-process writer registry and the delta reset (Wave 1c).

One writer per tenant directory, cached and validated by epoch: a
compaction publishes a new epoch and the next ``writer_for`` rebuilds
against it. ``writer_fresh`` serves the window before the first derive
(no pointer yet) with a base-less delta the first derivation absorbs.
``reset_delta`` is the compaction's file reset: close every map, delete
the three files, start empty.
"""

from __future__ import annotations

import logging
from pathlib import Path

from corpus_kb.kernels.arena_delta import (
    DEFAULT_ID_STRIDE,
    DELTA_F32,
    DELTA_IDS,
    DELTA_META,
    GROW_ROWS,
    DeltaMeta,
    delta_lock,
    forget_all_delta_views,
    forget_delta_view,
    init_delta_files,
    read_delta_meta,
)
from corpus_kb.kernels.arena_files import ArenaPointer, tenant_dir
from corpus_kb.kernels.arena_writer import ArenaDeltaWriter

logger = logging.getLogger(__name__)

_writers: dict[str, ArenaDeltaWriter] = {}


def writer_for(root: Path, tenant_id: str, pointer: ArenaPointer) -> ArenaDeltaWriter:
    """The writer for one live epoch, created or reused per process."""
    key = str(tenant_dir(root, tenant_id))
    stride = max(pointer.id_stride, DEFAULT_ID_STRIDE)
    with delta_lock():
        cached = _writers.get(key)
        if cached is not None and cached._meta.base_epoch == pointer.epoch:
            return cached
        if cached is not None:
            cached.close()
        meta = _meta_for_epoch(key, tenant_id, pointer, stride)
        writer = ArenaDeltaWriter(Path(key), meta)
        _writers[key] = writer
        return writer


def writer_fresh(
    root: Path, tenant_id: str, model: str, dims: int, id_stride: int = DEFAULT_ID_STRIDE
) -> ArenaDeltaWriter:
    """A delta writer without a base epoch (the pointer still absent)."""
    key = str(tenant_dir(root, tenant_id))
    with delta_lock():
        cached = _writers.get(key)
        usable = (
            cached is not None
            and cached._meta.base_epoch == 0
            and cached._meta.model == model
            and cached._meta.dims == dims
            and cached._meta.id_stride == id_stride
        )
        if usable and cached is not None:
            return cached
        meta = DeltaMeta(
            tenant_id=tenant_id,
            model=model,
            dims=dims,
            id_stride=id_stride,
            base_epoch=0,
            rows=0,
            capacity=GROW_ROWS,
            tombstone_ids=(),
            tombstone_rows=(),
        )
        init_delta_files(Path(key), meta)
        if cached is not None:
            cached.close()
        writer = ArenaDeltaWriter(Path(key), meta)
        _writers[key] = writer
        return writer


def forget_writers(root: Path, tenant_id: str) -> None:
    """Drop one tenant's writer and reader maps (the compaction uses it)."""
    forget_delta_view(str(tenant_dir(root, tenant_id)))
    with delta_lock():
        writer = _writers.pop(str(tenant_dir(root, tenant_id)), None)
    if writer is not None:
        writer.close()


def forget_all_writers() -> None:
    """Drop every writer and delta map (the test suite uses it)."""
    forget_all_delta_views()
    with delta_lock():
        cached = list(_writers.values())
        _writers.clear()
    for writer in cached:
        writer.close()


def reset_delta(root: Path, tenant_id: str) -> None:
    """Close one tenant's delta maps and delete the delta files.

    The compaction step calls this after the new epoch publishes: the
    epoch now holds every row, so the delta starts empty. A locked file
    stays on disk (Windows keeps an open mapping locked); the next reset
    removes it.
    """
    directory = tenant_dir(root, tenant_id)
    forget_writers(root, tenant_id)
    for name in (DELTA_F32, DELTA_IDS, DELTA_META):
        try:
            (directory / name).unlink()
        except OSError:
            logger.debug("Delta reset skipped a locked file: %s", name)


def _meta_for_epoch(key: str, tenant_id: str, pointer: ArenaPointer, stride: int) -> DeltaMeta:
    """The stored meta when it matches the epoch, else a fresh file set.

    The delta stride floors at ``DEFAULT_ID_STRIDE``: engine chunk ids
    are 36-character UUIDs, which can run longer than a base epoch's
    test-sized ids. The delta keeps its own stride; the base ids file is
    untouched.
    """
    stored = read_delta_meta(Path(key))
    matches = (
        stored is not None
        and stored.base_epoch == pointer.epoch
        and stored.model == pointer.model
        and stored.dims == pointer.dims
        and stored.id_stride == stride
    )
    if matches and stored is not None:
        return stored
    meta = DeltaMeta(
        tenant_id=tenant_id,
        model=pointer.model,
        dims=pointer.dims,
        id_stride=stride,
        base_epoch=pointer.epoch,
        rows=0,
        capacity=GROW_ROWS,
        tombstone_ids=(),
        tombstone_rows=(),
    )
    init_delta_files(Path(key), meta)
    return meta
