"""The ``[pynvml]`` GPU probe: present, absent, and failing paths.

``_setup/profiles.py::_detect_gpu_vram_gb`` is the only reader of the
optional ``pynvml`` extra.  Every other test patches the probe out, so
the extra's own feature path (import, init, per-device sum, shutdown)
never ran.  These tests inject a stand-in module, exactly like the
``[semchunk]``/``[datasketch]`` fakes: the logic runs without the extra
installed, and a real-extra test would add nothing the fake misses.
"""

from __future__ import annotations

import sys

import pytest

from corpus_kb._setup import profiles


class _FakeMemInfo:
    """The one attribute the probe reads from nvmlDeviceGetMemoryInfo."""

    def __init__(self, total: int) -> None:
        self.total = total


class _FakePynvml:
    """A stand-in pynvml that records the init/shutdown handshake."""

    def __init__(self, totals: list[int], calls: list[str]) -> None:
        self.totals = totals
        self.calls = calls
        self.fail_init = False
        self.fail_memory_info = False

    def nvmlInit(self) -> None:  # noqa: N802 - mirrors the NVML API
        self.calls.append("init")
        if self.fail_init:
            raise RuntimeError("driver mismatch")

    def nvmlShutdown(self) -> None:  # noqa: N802 - mirrors the NVML API
        self.calls.append("shutdown")

    def nvmlDeviceGetCount(self) -> int:  # noqa: N802 - mirrors the NVML API
        return len(self.totals)

    def nvmlDeviceGetHandleByIndex(  # noqa: N802 - mirrors the NVML API
        self, index: int
    ) -> int:
        return index

    def nvmlDeviceGetMemoryInfo(  # noqa: N802 - mirrors the NVML API
        self, handle: int
    ) -> _FakeMemInfo:
        if self.fail_memory_info:
            raise RuntimeError("device gone")
        return _FakeMemInfo(self.totals[handle])


def test_vram_sums_every_device_and_shuts_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two GPUs: the probe reports the total in GB and always shuts down."""
    calls: list[str] = []
    monkeypatch.setitem(sys.modules, "pynvml", _FakePynvml([4 * 1024**3, 8 * 1024**3], calls))

    vram_gb, detected = profiles._detect_gpu_vram_gb()

    assert detected is True
    assert vram_gb == pytest.approx(12.0)
    assert calls == ["init", "shutdown"]


def test_vram_absent_package_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """No pynvml: the honest (0.0, False) answer, not a false 0 GB."""
    monkeypatch.setitem(sys.modules, "pynvml", None)

    assert profiles._detect_gpu_vram_gb() == (0.0, False)


def test_vram_init_failure_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """A driver mismatch at init degrades instead of raising, and skips shutdown."""
    calls: list[str] = []
    fake = _FakePynvml([], calls)
    fake.fail_init = True
    monkeypatch.setitem(sys.modules, "pynvml", fake)

    assert profiles._detect_gpu_vram_gb() == (0.0, False)
    assert calls == ["init"]


def test_vram_failure_after_init_still_shuts_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """A device read that fails after init must not leak the NVML handle."""
    calls: list[str] = []
    fake = _FakePynvml([1024**3], calls)
    fake.fail_memory_info = True
    monkeypatch.setitem(sys.modules, "pynvml", fake)

    assert profiles._detect_gpu_vram_gb() == (0.0, False)
    assert calls == ["init", "shutdown"]
