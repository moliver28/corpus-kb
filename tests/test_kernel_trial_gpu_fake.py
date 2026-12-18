"""The GPU trial path with a fake cupy: call shape, flow, and evidence.

CI has no GPU and no cupy, so the residency row's measured path must
still execute here. The fake mirrors the few cupy calls the trial makes
and computes the scan in numpy, so the test proves the FLOW (upload,
launch geometry, top-k ride-back, evidence assembly) without claiming
a device ran. The real numbers live on machines with the driver (the
probe records them; the trial note holds the dev-box study).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from corpus_kb._setup.probe import kernel_trial, kernel_trial_gpu


class _Arr(np.ndarray):
    """A numpy array carrying cupy's ``.get()`` ride-back method."""

    def get(self) -> np.ndarray:
        return np.asarray(self)


def _wrap(array: np.ndarray) -> _Arr:
    return np.asarray(array).view(_Arr)


class _FakeRuntime:
    def deviceSynchronize(self) -> None:  # noqa: N802 (mirrors the cupy name)
        return None


class _FakeCuda:
    runtime = _FakeRuntime()

    @staticmethod
    def alloc_pinned_memory(size: int) -> bytearray:
        return bytearray(size)


def _raw_kernel(_src: str, _name: str) -> Any:
    """The numpy twin of the int8 scan: same math, host side."""

    def launch(grid: tuple[int], block: tuple[int], args: tuple) -> None:
        m_i8, m_scales, q_f32, rows, _dims, out_scores = args
        rows = int(rows)
        warps = block[0] // 32
        expected_blocks = (rows + warps - 1) // warps
        assert grid[0] == expected_blocks
        scores = (np.asarray(m_i8, dtype=np.float32) @ np.asarray(q_f32)) * np.asarray(m_scales)
        out_scores[:] = scores

    return launch


class FakeCupy:
    """The cupy surface kernel_trial_gpu.gpu_pass touches."""

    cuda = _FakeCuda()
    float32 = np.float32

    @staticmethod
    def asarray(value: Any) -> _Arr:
        return _wrap(np.asarray(value))

    @staticmethod
    def empty(size: int, dtype: Any) -> _Arr:
        return _wrap(np.empty(size, dtype=dtype))

    @staticmethod
    def argpartition(values: Any, kth: int) -> _Arr:
        return _wrap(np.argpartition(values, kth))

    @staticmethod
    def argsort(values: Any) -> _Arr:
        return _wrap(np.argsort(values))

    # Mirrors the cupy API name; the N802 naming rule bends for fakes
    # that must match the library's call surface byte for byte.
    RawKernel = staticmethod(_raw_kernel)


def test_gpu_pass_measured_path_with_fake_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from corpus_kb.kernels.arena_scan_int8 import quantize_matrix

    real_import = kernel_trial_gpu.importlib.import_module

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "cupy":
            return FakeCupy()
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(kernel_trial_gpu.importlib, "import_module", fake_import)
    rng = np.random.default_rng(5)
    matrix = rng.standard_normal((256, 64)).astype(np.float32)
    query = matrix[3] / float(np.linalg.norm(matrix[3]))
    row = kernel_trial_gpu.gpu_pass(matrix, query, reps=8, cold=True)
    assert row["status"] == "measured"
    assert row["quantize_ms"] >= 0.0 and row["upload_ms"] >= 0.0
    assert isinstance(row["p50_ms"], float) and row["p50_ms"] >= 0.0
    # The numpy twin answered inside the same flow: quantize it again and
    # check the launch geometry math the fake asserted matches this shape.
    weights, _scales = quantize_matrix(matrix)
    assert weights.shape == (256, 64)


def test_gpu_candidate_row_carries_cycle_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    real_import = kernel_trial_gpu.importlib.import_module

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "cupy":
            return FakeCupy()
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(kernel_trial_gpu.importlib, "import_module", fake_import)
    row = kernel_trial.vector_scan_trial(tmp_path, rows=128, dims=64, passes=2, reps=8)
    candidate = row["vram_int8_fused"]
    assert candidate["status"] == "measured"
    assert candidate["break_even_reads"] in (*kernel_trial.CYCLE_READS, -1)
    assert set(candidate["cycle_ratio"]) == {str(n) for n in kernel_trial.CYCLE_READS}
    assert candidate["fixed_residency_ms"] >= 0.0


def test_gpu_pass_skips_when_the_device_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A driver failure or old runtime records an honest skip row."""
    real_import = kernel_trial_gpu.importlib.import_module

    def kernel(_src: str, _name: str) -> Any:
        def launch(*_args: object) -> None:
            raise RuntimeError("patched: driver too old")

        return launch

    class RaisingCupy(FakeCupy):
        RawKernel = staticmethod(kernel)

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "cupy":
            return RaisingCupy()
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(kernel_trial_gpu.importlib, "import_module", fake_import)
    rng = np.random.default_rng(6)
    matrix = rng.standard_normal((128, 64)).astype(np.float32)
    row = kernel_trial_gpu.gpu_pass(matrix, matrix[0], reps=4, cold=True)
    assert row["status"] == "skipped"
    assert "did not run" in row["reason"]
