"""Wave 5 trial rows: the decision rule, the honest skips, the curve.

The rule tests are pure (D6): synthetic measured tables in, one binding
out. The trial-row tests run at toy scale and patch the accelerators,
so they hold on every machine — with or without numba, with or without
a GPU.
"""

from __future__ import annotations

from typing import Any

import pytest

from corpus_kb._setup.probe import bindings, kernel_trial
from corpus_kb._setup.probe.writers import KERNEL_MS_EDGES, stable_band

FULL_SCALE_ROWS = kernel_trial.TRIAL_ROWS


def _measured(
    ratios: tuple[float, float] = (3.1, 3.6),
    break_even: int = 800,
    avx2: bool = True,
    vram_bytes: int = 12 * 1024 * 1024 * 1024,
    rows: int = FULL_SCALE_ROWS,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "status": "measured",
        "scale": {"rows": rows, "dims": 2560, "passes": 2, "reps": 64},
        "blas_float32_p50_ms_band": "b16_26",
        "numba_int8": {
            "status": "measured",
            "ratios": list(ratios),
            "min_ratio": min(ratios),
            "passes": [
                {"status": "measured", "p50_ms": 6.0, "threads": 16, "cold": i == 0}
                for i in range(2)
            ],
        },
        "vram_int8_fused": {
            "status": "measured",
            "ratios": [20.0, 21.0],
            "min_ratio": 20.0,
            "break_even_reads": break_even,
            "fixed_residency_ms": 1600.0,
            "passes": [{"status": "measured", "p50_ms": 0.9, "cold": i == 0} for i in range(2)],
        },
    }
    return {
        "trials": {"vector_scan": row, "query_bind": {"status": "skipped", "reason": "x"}},
        "hardware": {
            "isa": {"avx2": avx2},
            "gpu": {"vram_bytes": vram_bytes},
            "cores": {"physical": 10},
            "ram_bytes": {"bytes": 34359738368},
        },
    }


def test_full_scale_cpu_win_records_the_binding() -> None:
    resolved = bindings.resolve_bindings(_measured())["vector_scan"]
    assert resolved["chosen"] == "numba_int8_avx2"
    assert resolved["decided_by"] == "measured"


def test_cpu_kernel_wins_when_both_rows_clear() -> None:
    resolved = bindings.resolve_bindings(_measured(break_even=400))["vector_scan"]
    assert resolved["chosen"] == "numba_int8_avx2"
    assert resolved["candidates"]["vram_int8_fused"]["eligible"] is True


def test_one_weak_pass_blocks_the_row() -> None:
    resolved = bindings.resolve_bindings(_measured(ratios=(3.1, 1.9), break_even=2000))[
        "vector_scan"
    ]
    assert resolved["chosen"] == "default"
    assert resolved["decided_by"] == "measured"


def test_no_avx2_blocks_the_cpu_row() -> None:
    resolved = bindings.resolve_bindings(_measured(avx2=False, break_even=2000))["vector_scan"]
    assert resolved["chosen"] == "default"
    assert resolved["candidates"]["numba_int8_avx2"]["eligible"] is False


def test_small_vram_blocks_the_vram_row() -> None:
    resolved = bindings.resolve_bindings(
        _measured(ratios=(1.1, 1.2), vram_bytes=4 * 1024 * 1024 * 1024)
    )["vector_scan"]
    assert resolved["chosen"] == "default"
    assert resolved["candidates"]["vram_int8_fused"]["eligible"] is False


def test_break_even_past_the_limit_blocks_the_vram_row() -> None:
    resolved = bindings.resolve_bindings(_measured(ratios=(1.1, 1.2), break_even=1600))[
        "vector_scan"
    ]
    assert resolved["chosen"] == "default"
    assert resolved["candidates"]["vram_int8_fused"]["eligible"] is False
    # The margin stays honest evidence: 1000 reads is 0.62 of the way to
    # this machine's 1600-read break-even.
    assert resolved["candidates"]["vram_int8_fused"]["margin"] == 0.62


def test_missing_trial_row_defaults() -> None:
    measured = {
        "trials": {"query_bind": {"status": "skipped", "reason": "x"}},
        "hardware": {
            "cores": {"status": "skipped", "reason": "x"},
            "ram_bytes": {"status": "skipped", "reason": "x"},
        },
    }
    resolved = bindings.resolve_bindings(measured)["vector_scan"]
    assert resolved["chosen"] == "default" and resolved["decided_by"] == "default"


def test_skipped_trial_row_defaults() -> None:
    measured = _measured()
    measured["trials"]["vector_scan"] = {"status": "skipped", "reason": "no RAM"}
    resolved = bindings.resolve_bindings(measured)["vector_scan"]
    assert resolved["chosen"] == "default" and resolved["decided_by"] == "default"


def test_smoke_scale_cannot_move_the_binding() -> None:
    resolved = bindings.resolve_bindings(_measured(rows=256))["vector_scan"]
    assert resolved["chosen"] == "default" and resolved["decided_by"] == "smoke"


def test_resolver_is_pure() -> None:
    measured = _measured()
    first = bindings.resolve_bindings(measured)
    second = bindings.resolve_bindings(dict(measured))
    assert first["vector_scan"] == second["vector_scan"]


def test_malformed_candidate_rows_stay_ineligible() -> None:
    measured = _measured()
    row = measured["trials"]["vector_scan"]
    row["numba_int8"] = "not even a dict"
    row["vram_int8_fused"] = {
        "status": "measured",
        "ratios": [3.0, 3.0],
        "break_even_reads": "not-a-number",
    }
    resolved = bindings.resolve_bindings(measured)["vector_scan"]
    assert resolved["chosen"] == "default"
    assert resolved["candidates"]["numba_int8_avx2"]["eligible"] is False
    assert resolved["candidates"]["numba_int8_avx2"]["margin"] is None
    assert resolved["candidates"]["vram_int8_fused"]["eligible"] is False

    row["numba_int8"] = {"status": "measured", "ratios": "not-a-list"}
    row["vram_int8_fused"] = "also not a dict"
    resolved = bindings.resolve_bindings(measured)["vector_scan"]
    assert resolved["chosen"] == "default"
    assert resolved["candidates"]["vram_int8_fused"]["eligible"] is False


def test_memory_error_skips_the_trial(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise MemoryError("patched")

    monkeypatch.setattr(kernel_trial, "_trial_matrix", refuse)
    row = kernel_trial.vector_scan_trial(tmp_path, rows=64, dims=32, passes=1, reps=4)
    assert row["status"] == "skipped"
    assert "RAM" in row["reason"]


def test_import_error_skips_the_int8_pass(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        __import__("sys").modules, "corpus_kb.kernels.arena_scan_int8", None
    )
    row = kernel_trial.vector_scan_trial(tmp_path, rows=64, dims=32, passes=1, reps=4)
    assert row["numba_int8"]["status"] == "skipped"
    assert "numba is missing" in row["numba_int8"]["reason"]


def test_trial_skips_the_cpu_row_without_numba(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from corpus_kb.kernels import arena_scan_int8

    monkeypatch.setattr(arena_scan_int8, "scan_available", lambda: False)
    row = kernel_trial.vector_scan_trial(tmp_path, rows=64, dims=32, passes=1, reps=4)
    assert row["numba_int8"]["status"] == "skipped"


def test_trial_measured_int8_path_shape(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The measured int8 path runs its full row shape without a device.

    Patching ``scan_available`` exercises the timing path on machines
    without numba too (scan_scores answers None there and the timings
    are synthetic); this test pins the row SHAPE, not evidence.
    """
    from corpus_kb.kernels import arena_scan_int8

    monkeypatch.setattr(arena_scan_int8, "scan_available", lambda: True)
    row = kernel_trial.vector_scan_trial(tmp_path, rows=128, dims=64, passes=2, reps=8)
    candidate = row["numba_int8"]
    assert candidate["status"] == "measured"
    assert len(candidate["ratios"]) == 2
    assert candidate["passes"][0]["threads_source"].startswith("os-cpu-count")
    assert candidate["min_ratio"] == min(candidate["ratios"])


def test_trial_skips_the_gpu_row_without_cupy(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from corpus_kb._setup.probe import kernel_trial_gpu

    real_import_module = kernel_trial_gpu.importlib.import_module

    def refuse(name: str, *args: object, **kwargs: object) -> object:
        if name == "cupy":
            raise ImportError("patched absent")
        return real_import_module(name, *args, **kwargs)

    monkeypatch.setattr(kernel_trial_gpu.importlib, "import_module", refuse)
    row = kernel_trial.vector_scan_trial(tmp_path, rows=64, dims=32, passes=1, reps=4)
    assert row["vram_int8_fused"]["status"] == "skipped"


def test_trial_measures_the_blas_and_carries_scale(tmp_path: Any) -> None:
    row = kernel_trial.vector_scan_trial(tmp_path, rows=512, dims=64, passes=2, reps=64)
    assert row["status"] == "measured"
    assert row["scale"]["rows"] == 512
    band = row["blas_float32_p50_ms_band"]
    assert isinstance(band, str) or band.get("status") == "skipped"


def test_cycle_curve_and_break_even_math() -> None:
    curve = kernel_trial._cycle_curve(1600.0, 0.9, 20.0)
    cpu = kernel_trial.DERIVE_BASE_MS + 800 * 20.0
    gpu = kernel_trial.DERIVE_BASE_MS + 1600.0 + 800 * 0.9
    assert curve["800"] == round(cpu / gpu, 2)
    assert curve["800"] >= 2.0
    assert kernel_trial._break_even(1600.0, 0.9, 20.0) == 800
    assert kernel_trial._break_even(1600.0, 20.0, 20.0) == -1


def test_kernel_bands_hold_the_trial_physics() -> None:
    """The BLAS op (18.5 ms) and the int8 op (5.1 ms) sit in distinct bands."""
    blas = stable_band([18.0, 18.5, 19.0], KERNEL_MS_EDGES)
    int8 = stable_band([5.0, 5.1, 5.2], KERNEL_MS_EDGES)
    gpu = stable_band([0.9, 0.92, 0.94], KERNEL_MS_EDGES)
    assert blas == "b16_26"
    assert int8 == "b3.5_6"
    assert gpu == "b0.5_1"
