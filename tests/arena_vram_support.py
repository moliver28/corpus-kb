"""Shared fakes and arena fixtures for the VRAM residency tests.

The fake mirrors the cupy surface ``arena_vram`` touches and computes
the scan in numpy (the same twin the trial fake uses), so tests prove
the FLOW (materialize, launch geometry, candidate ride-back) without
claiming a device ran. The arena fixtures match the Wave 5 int8 tests'
shapes (``test_arena_scan_int8``): unit rows with one dominant
dimension each, so the top-k order is stable.
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np


class Arr(np.ndarray):
    """A numpy array carrying cupy's ``.get()`` ride-back method."""

    def get(self) -> np.ndarray:
        return np.asarray(self)

    def __getitem__(self, item: Any) -> Any:
        out = super().__getitem__(item)
        return out.view(Arr) if isinstance(out, np.ndarray) and out.ndim else out

    def __setitem__(self, item: Any, value: Any) -> None:
        super().__setitem__(item, np.asarray(value))


def wrap(array: Any) -> Arr:
    return np.asarray(array).view(Arr)


class FakeRuntime:
    """The ``cupy.cuda.runtime`` surface: sync plus the memory probe."""

    def deviceSynchronize(self) -> None:  # noqa: N802 (mirrors the cupy name)
        return None

    memGetInfo = staticmethod(lambda: (1 << 32, 1 << 33))  # free, total  # noqa: N815


class FakeCuda:
    runtime = FakeRuntime()

    @staticmethod
    def alloc_pinned_memory(size: int) -> bytearray:
        return bytearray(size)


def raw_kernel(_src: str, _name: str) -> Any:
    """The numpy twin of the fused int8 scan, asserting launch geometry."""

    def launch(grid: tuple[int], block: tuple[int], args: tuple) -> None:
        m_i8, m_scales, q_f32, rows, _dims, out_scores = args
        rows = int(rows)
        warps = block[0] // 32
        assert grid[0] == (rows + warps - 1) // warps
        scores = (np.asarray(m_i8, dtype=np.float32) @ np.asarray(q_f32)) * np.asarray(m_scales)
        out_scores[:] = scores

    return launch


class FakeCupy:
    """The cupy surface arena_vram touches."""

    cuda = FakeCuda()
    int8 = np.int8
    float32 = np.float32

    @staticmethod
    def asarray(value: Any) -> Arr:
        return wrap(np.asarray(value))

    @staticmethod
    def empty(shape: Any, dtype: Any) -> Arr:
        return wrap(np.empty(shape, dtype=dtype))

    @staticmethod
    def argpartition(values: Any, kth: int) -> Arr:
        return wrap(np.argpartition(values, kth))

    RawKernel = staticmethod(raw_kernel)


ROWS, DIMS = 24, 32


def separated_matrix(rows: int = ROWS, dims: int = DIMS) -> np.ndarray:
    """Unit rows with one dominant dimension each: the top-1 is stable."""
    matrix = np.zeros((rows, dims), dtype=np.float32)
    for i in range(rows):
        matrix[i, i % dims] = 10.0
        matrix[i, (i + 1) % dims] = 0.001
    norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))[:, None]
    return matrix / norms


def write_epoch(directory: Any, matrix: np.ndarray, int8: bool = False, epoch: int = 1) -> Any:
    """One tenant directory holding the epoch files (and the kernel copy)."""
    directory.mkdir(parents=True, exist_ok=True)
    rows, dims = matrix.shape
    np.ascontiguousarray(matrix).tofile(directory / f"epoch-{epoch}.f32")
    stride = 8
    id_buf = np.full((rows, stride), 32, dtype=np.uint8)
    for i in range(rows):
        id_buf[i] = np.frombuffer(f"s{i:07d}".encode(), dtype=np.uint8)
    id_buf.tofile(directory / f"epoch-{epoch}.ids")
    if int8:
        from corpus_kb.kernels.arena_scan_int8 import quantize_matrix

        weights, scales = quantize_matrix(matrix)
        weights.tofile(directory / f"epoch-{epoch}.i8")
        scales.tofile(directory / f"epoch-{epoch}.scales")
    pointer = {
        "epoch": epoch,
        "id_stride": stride,
        "model": "m",
        "rows": rows,
        "schema_version": 1,
        "tenant_id": "t",
        "watermark": None,
        "dims": dims,
    }
    (directory / "pointer.json").write_text(json.dumps(pointer, sort_keys=True), encoding="utf-8")
    return directory


def arena_pointer(directory: Any, epoch: int, rows: int = ROWS, dims: int = DIMS) -> Any:
    """The pointer object matching one written epoch (id stride 8)."""
    from corpus_kb.kernels.arena_files import ArenaPointer

    return ArenaPointer(
        epoch=epoch, rows=rows, dims=dims, model="m", tenant_id="t", watermark=None, id_stride=8
    )
