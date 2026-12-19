"""The VRAM residency runtime with a fake cupy: flow, fallback, parity.

CI has no GPU and no cupy, so the residency path must still execute
here. The fake lives in ``tests.arena_vram_support``; no test requires
a real GPU — the real numbers live on machines with the driver, and the
probe (not CI) records them.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pytest

from corpus_kb.kernels import arena_search, arena_vram
from corpus_kb.kernels.arena_delta import DeltaMeta, init_delta_files
from corpus_kb.kernels.arena_scan_int8 import VARIANT, quantize_matrix
from corpus_kb.kernels.arena_vram import VRAM_VARIANT
from corpus_kb.kernels.bindings_reader import KernelBinding, forget_bindings
from tests import arena_vram_support as support
from tests.arena_vram_support import FakeCupy, FakeRuntime


@pytest.fixture(autouse=True)
def _fake_device(monkeypatch: pytest.MonkeyPatch):
    """Every test sees the fake cupy and a clean residency registry."""
    real_import = arena_vram.importlib.import_module

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "cupy":
            return FakeCupy()
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(arena_vram.importlib, "import_module", fake_import)
    arena_vram.forget_all()
    arena_vram.forget_device_check()
    yield
    arena_vram.forget_all()


def _recorded(variant: str) -> KernelBinding:
    return KernelBinding(variant=variant, source="recorded")


def test_vram_binding_runs_the_device_arm(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    monkeypatch.setattr(
        arena_search, "resolve_vector_scan_binding", lambda: _recorded(VRAM_VARIANT)
    )
    monkeypatch.setattr(arena_search, "vram_available", lambda: True)
    forget_bindings()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", matrix[5].tolist(), 3)
    assert hits is not None and hits[0][0] == "s0000005"
    assert str(tenant) in arena_vram._resident, "the residency never materialized"


def test_vram_scores_match_the_int8_reference(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    monkeypatch.setattr(
        arena_search, "resolve_vector_scan_binding", lambda: _recorded(VRAM_VARIANT)
    )
    monkeypatch.setattr(arena_search, "vram_available", lambda: True)
    forget_bindings()
    unit = matrix[5] / float(np.linalg.norm(matrix[5]))
    weights, scales = quantize_matrix(matrix)
    reference = (weights.astype(np.float32) @ unit) * scales
    order = np.argsort(-reference)[:3]
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", matrix[5].tolist(), 3)
    assert hits is not None
    got = [item[0] for item in hits]
    assert len(got) == 3
    # The BLAS reference and the kernel take different float paths, so a
    # near-tie pair can swap the last slot across platforms (arm64 vs
    # x86). Every hit must sit inside the kernel-error band of the
    # reference, and the arm's own (-score, chunk_id) order must hold.
    band = float(reference[order[2]]) - 1e-4
    expected = {f"s{i:07d}" for i in np.flatnonzero(reference >= band)}
    assert set(got) <= expected
    scores = dict(hits)
    assert got == sorted(got, key=lambda cid: (-scores[cid], cid))
    for chunk_id, score in hits:
        row = int(chunk_id[1:])
        now = float(reference[row])
        assert score == pytest.approx(now, abs=1e-4)


def test_vram_arm_matches_the_cpu_int8_arm(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Same fixture, both arms: same ids, and the quantized scores agree."""
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    query = matrix[5].tolist()
    monkeypatch.setattr(
        arena_search, "resolve_vector_scan_binding", lambda: _recorded(VRAM_VARIANT)
    )
    monkeypatch.setattr(arena_search, "vram_available", lambda: True)
    forget_bindings()
    vram_hits = arena_search.arena_top_k(tenant.parent, "t", "m", query, 5)
    monkeypatch.setattr(arena_search, "resolve_vector_scan_binding", lambda: _recorded(VARIANT))
    monkeypatch.setattr(arena_search, "scan_available", lambda: True)
    forget_bindings()
    cpu_hits = arena_search.arena_top_k(tenant.parent, "t", "m", query, 5)
    assert vram_hits is not None and cpu_hits is not None
    assert [i for i, _ in vram_hits] == [i for i, _ in cpu_hits]
    for (_, a), (_, b) in zip(vram_hits, cpu_hits, strict=True):
        assert a == pytest.approx(b, abs=1e-4)


def test_binding_recorded_without_cupy_falls_back_to_host(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The CI shape: the win is recorded, this machine has no cupy."""
    caplog.set_level(logging.INFO)
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=False)
    monkeypatch.setattr(
        arena_search, "resolve_vector_scan_binding", lambda: _recorded(VRAM_VARIANT)
    )
    monkeypatch.setattr(arena_search, "vram_available", lambda: False)
    forget_bindings()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", matrix[5].tolist(), 3)
    assert hits is not None and hits[0][0] == "s0000005"
    assert hits[0][1] == pytest.approx(1.0, abs=1e-4)
    assert "VRAM floor" in caplog.text
    assert not arena_vram._resident


def test_upload_fails_open_to_the_host_arm(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A device refusal mid-read falls back; the read still answers."""
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    monkeypatch.setattr(
        arena_search, "resolve_vector_scan_binding", lambda: _recorded(VRAM_VARIANT)
    )
    monkeypatch.setattr(arena_search, "vram_available", lambda: True)
    monkeypatch.setattr(
        arena_vram, "materialized", lambda pointer, directory: None
    )  # the device refused the upload
    forget_bindings()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", matrix[5].tolist(), 3)
    assert hits is not None and hits[0][0] == "s0000005"


def test_residency_rematerializes_on_compaction(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=True, epoch=1)
    entry = arena_vram.materialized(support.arena_pointer(tenant, 1), tenant)
    assert entry is not None and entry.pointer.epoch == 1
    support.write_epoch(tenant, matrix, int8=True, epoch=2)
    entry = arena_vram.materialized(support.arena_pointer(tenant, 2), tenant)
    assert entry is not None and entry.pointer.epoch == 2
    assert len(arena_vram._resident) == 1, "the old epoch's copy stayed resident"


def test_forget_arena_frees_the_residency(tmp_path: Any) -> None:
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    assert arena_vram.materialized(support.arena_pointer(tenant, 1), tenant) is not None
    arena_search.forget_arena(tenant.parent, "t")
    assert not arena_vram._resident


def test_tombstoned_base_rows_never_return(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    init_delta_files(
        tenant,
        DeltaMeta(
            tenant_id="t",
            model="m",
            dims=support.DIMS,
            id_stride=8,
            base_epoch=1,
            rows=0,
            capacity=8,
            tombstone_ids=("s0000005",),
            tombstone_rows=(),
        ),
    )
    monkeypatch.setattr(
        arena_search, "resolve_vector_scan_binding", lambda: _recorded(VRAM_VARIANT)
    )
    monkeypatch.setattr(arena_search, "vram_available", lambda: True)
    forget_bindings()
    hits = arena_search.arena_top_k(tenant.parent, "t", "m", matrix[5].tolist(), 3)
    assert hits is not None
    assert "s0000005" not in [item[0] for item in hits]
    assert len(hits) == 3


def test_free_room_shortfall_skips_the_residency_honestly(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = support.separated_matrix()
    tenant = support.write_epoch(tmp_path / "arena" / "t", matrix, int8=True)
    monkeypatch.setattr(
        FakeRuntime,
        "memGetInfo",
        staticmethod(lambda: (10, 1 << 33)),  # free covers nothing
    )
    arena_vram.forget_device_check()
    assert arena_vram.materialized(support.arena_pointer(tenant, 1), tenant) is None
    assert not arena_vram._resident


def test_small_vram_floor_refuses_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """A device under the design's 8 GB residency floor never arms."""
    monkeypatch.setattr(FakeRuntime, "memGetInfo", staticmethod(lambda: (1 << 30, 4 << 30)))
    arena_vram.forget_device_check()
    assert arena_vram.vram_available() is False
    arena_vram.forget_device_check()
