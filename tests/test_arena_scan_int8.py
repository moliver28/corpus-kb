"""The Wave 5 int8 scan kernel: math, activation, and honest fallback.

The kernel runs only where the probe recorded the win and numba is
installed. Every test here pins the platform-safe path: no GPU rows,
no OS probes — just arrays, files, and patched bindings.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from corpus_kb.kernels import arena_derive, arena_search
from corpus_kb.kernels.arena_files import int8_epoch_files
from corpus_kb.kernels.arena_scan_int8 import (
    VARIANT,
    quantize_matrix,
    scan_available,
    scan_scores,
)
from corpus_kb.kernels.bindings_reader import KernelBinding, forget_bindings

HAS_NUMBA = scan_available()

ROWS, DIMS = 24, 32


def _separated_matrix() -> np.ndarray:
    """Unit rows with one dominant dimension each: the top-1 is stable."""
    matrix = np.zeros((ROWS, DIMS), dtype=np.float32)
    for i in range(ROWS):
        matrix[i, i % DIMS] = 10.0
        matrix[i, (i + 1) % DIMS] = 0.001
    norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))[:, None]
    return matrix / norms


def _write_epoch(directory: Path, matrix: np.ndarray, int8: bool = False) -> Path:
    """One tenant directory holding the epoch files (and the kernel copy)."""
    directory.mkdir(parents=True, exist_ok=True)
    rows, dims = matrix.shape
    np.ascontiguousarray(matrix).tofile(directory / "epoch-1.f32")
    stride = 8
    id_buf = np.full((rows, stride), 32, dtype=np.uint8)
    for i in range(rows):
        id_buf[i] = np.frombuffer(f"s{i:07d}".encode(), dtype=np.uint8)
    id_buf.tofile(directory / "epoch-1.ids")
    if int8:
        weights, scales = quantize_matrix(matrix)
        weights.tofile(directory / "epoch-1.i8")
        scales.tofile(directory / "epoch-1.scales")
    pointer = {
        "epoch": 1,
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


def _recorded(variant: str) -> KernelBinding:
    return KernelBinding(variant=variant, source="recorded")


@pytest.fixture(autouse=True)
def _release_maps(tmp_path: Path):
    yield
    arena_search.forget_arena(tmp_path / "arena", "t")


def test_quantize_matrix_rounds_inside_half_a_step() -> None:
    rng = np.random.default_rng(7)
    matrix = rng.standard_normal((6, 16)).astype(np.float32)
    weights, scales = quantize_matrix(matrix)
    dequantized = weights.astype(np.float32) * scales[:, None]
    assert np.abs(dequantized - matrix).max() <= float(scales.max()) / 2.0 + 1e-6


def test_quantize_matrix_zero_row_and_output_shape() -> None:
    matrix = np.zeros((2, 8), dtype=np.float32)
    matrix[1] = 1.0
    weights, scales = quantize_matrix(matrix)
    assert scales[0] == 1.0 and np.all(weights[0] == 0)
    assert weights.dtype == np.int8 and weights.flags.c_contiguous
    assert scales.dtype == np.float32


@pytest.mark.skipif(not HAS_NUMBA, reason="numba is not installed")
def test_scan_scores_match_the_numpy_reference() -> None:
    rng = np.random.default_rng(11)
    matrix = rng.standard_normal((64, 48)).astype(np.float32)
    weights, scales = quantize_matrix(matrix)
    query = np.ascontiguousarray(rng.standard_normal(48).astype(np.float32))
    got = scan_scores(weights, scales, query)
    reference = (weights.astype(np.float32) @ query) * scales
    assert got is not None and np.allclose(got, reference, atol=1e-3)


def test_scan_scores_return_none_without_the_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from corpus_kb.kernels import arena_scan_int8

    monkeypatch.setattr(arena_scan_int8, "_int8_gemv", None)
    assert scan_scores(np.zeros((2, 2), dtype=np.int8), np.ones(2), np.zeros(2)) is None


def test_default_binding_runs_the_blas_arm(tmp_path: Path) -> None:
    matrix = _separated_matrix()
    tenant = _write_epoch(tmp_path / "arena" / "t", matrix)
    query = matrix[5].tolist()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", query, 3)
    assert hits is not None and hits[0][0] == "s0000005"


@pytest.mark.skipif(not HAS_NUMBA, reason="numba is not installed")
def test_recorded_int8_binding_runs_the_kernel_arm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _separated_matrix()
    tenant = _write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    monkeypatch.setattr(arena_search, "resolve_vector_scan_binding", lambda: _recorded(VARIANT))
    kernel_calls: list[np.ndarray] = []
    real_scan_scores = arena_search.scan_scores

    def recording_scan(m_i8: Any, m_scales: Any, query: np.ndarray) -> np.ndarray | None:
        kernel_calls.append(np.asarray(query))
        return real_scan_scores(m_i8, m_scales, query)

    monkeypatch.setattr(arena_search, "scan_scores", recording_scan)
    forget_bindings()
    query = matrix[5].tolist()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", query, 3)
    assert hits is not None and hits[0][0] == "s0000005"
    assert kernel_calls, "the int8 kernel did not run"


def test_missing_kernel_copy_falls_back_to_blas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Binding recorded, backend present, but the kernel copy never landed."""
    import logging

    caplog.set_level(logging.INFO)
    matrix = _separated_matrix()
    tenant = _write_epoch(tmp_path / "arena" / "t", matrix, int8=False)
    monkeypatch.setattr(arena_search, "resolve_vector_scan_binding", lambda: _recorded(VARIANT))
    monkeypatch.setattr(arena_search, "scan_available", lambda: True)
    forget_bindings()
    query = matrix[5].tolist()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", query, 3)
    assert hits is not None and hits[0][0] == "s0000005"
    assert "int8 kernel copy is missing" in caplog.text


def test_kernel_copy_present_without_backend_maps_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy maps even without a backend; the scores fall back to BLAS.

    This is the CI shape: the probe recorded the win on another machine,
    the derive wrote the int8 copy, but numba is not installed here.
    """
    matrix = _separated_matrix()
    tenant = _write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    monkeypatch.setattr(arena_search, "resolve_vector_scan_binding", lambda: _recorded(VARIANT))
    monkeypatch.setattr(arena_search, "scan_available", lambda: True)
    forget_bindings()
    query = matrix[5].tolist()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", query, 3)
    assert hits is not None and hits[0][0] == "s0000005"
    assert hits[0][1] == pytest.approx(1.0, abs=1e-4)


def test_recorded_variant_without_numba_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    caplog.set_level(logging.INFO)
    matrix = _separated_matrix()
    tenant = _write_epoch(tmp_path / "arena" / "t", matrix)
    monkeypatch.setattr(arena_search, "resolve_vector_scan_binding", lambda: _recorded(VARIANT))
    monkeypatch.setattr(arena_search, "scan_available", lambda: False)
    forget_bindings()
    query = matrix[5].tolist()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", query, 3)
    assert hits is not None and hits[0][0] == "s0000005"
    assert "needs numba" in caplog.text


def test_derive_writes_the_kernel_copy_only_for_the_win(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = _separated_matrix()
    monkeypatch.setattr(arena_derive, "resolve_vector_scan_binding", lambda: _recorded(VARIANT))
    monkeypatch.setattr(arena_derive, "scan_available", lambda: True)
    forget_bindings()
    wrote = arena_derive._maybe_write_int8_copy(matrix, tmp_path, 1)
    i8_path, scales_path = int8_epoch_files(tmp_path, 1)
    assert wrote and i8_path.exists() and scales_path.exists()

    monkeypatch.setattr(
        arena_derive,
        "resolve_vector_scan_binding",
        lambda: KernelBinding(variant="default", source="default"),
    )
    forget_bindings()
    assert arena_derive._maybe_write_int8_copy(matrix, tmp_path, 2) is False
    assert not int8_epoch_files(tmp_path, 2)[0].exists()


def test_empty_matrix_writes_no_kernel_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(arena_derive, "resolve_vector_scan_binding", lambda: _recorded(VARIANT))
    forget_bindings()
    assert (
        arena_derive._maybe_write_int8_copy(np.zeros((0, 0), dtype=np.float32), tmp_path, 1)
        is False
    )


def test_reader_knows_the_wave5_variants(tmp_path: Path) -> None:
    """The recorded Wave 5 variants pass the reader; junk still re-derives."""
    import json as _json

    from corpus_kb.kernels.bindings_reader import resolve_vector_scan_binding

    for variant in ("numba_int8_avx2", "vram_int8_fused"):
        directory = tmp_path / variant
        directory.mkdir(parents=True)
        machine = {"schema_version": 1, "fingerprint": {"id": "sha256:abc"}}
        payload = {
            "schema_version": 1,
            "fingerprint_id": "sha256:abc",
            "bindings": {"vector_scan": {"chosen": variant, "decided_by": "measured"}},
        }
        (directory / "machine.json").write_text(_json.dumps(machine), encoding="utf-8")
        (directory / "kernel_bindings.json").write_text(_json.dumps(payload), encoding="utf-8")
        binding = resolve_vector_scan_binding(directory)
        assert binding.variant == variant and binding.source == "recorded"
