"""Degraded boot and idle rows of the install probe (latency pass Wave 0c).

The boot row spawns the engine three times in degraded mode (dead
embedder host, scratch DuckDB store, no UI) and times spawn to first
served request. The idle rows watch the last booted engine process over
a 60 second silent window and record CPU share and resident memory.

Every number lands in ``machine_timings.json`` as a noise-gated band or
an honest skip (design D8): a machine that cannot boot the engine
records why instead of a junk band. The trial measures the machine, not
the model service, so it never talks to a live embedder. The spawn
mechanics live in ``bootprocess.py``.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from corpus_kb._setup.probe.bootprocess import (
    READY_DEADLINE_S,
    console_script,
    one_boot,
    pick_base_port,
    terminate_tree,
)
from corpus_kb._setup.probe.writers import (
    BOOT_MS_EDGES,
    IDLE_CPU_PCT_EDGES,
    IDLE_RSS_MB_EDGES,
    skip,
    stable_band,
)

if TYPE_CHECKING:
    from subprocess import Popen

    import psutil

#: Boot runs, the idle window, its sample count, and the settle sleep
#: between boots (port settle, bench P1 precedent).
BOOT_RUNS = 3
IDLE_WINDOW_S = 60.0
IDLE_SAMPLES = 6
_SETTLE_S = 1.0


def boot_rows() -> dict[str, Any]:
    """Run three degraded boots, then the idle watch on the last engine.

    Returns the two ``machine_timings.json`` degraded sections:
    ``boot_to_first_use`` and ``idle_engine``. Each guard degrades to an
    honest skip: a machine without duckdb, without the console script,
    without the lexical index, or without a free port records why.
    """
    try:
        import duckdb  # noqa: F401
    except ImportError:
        return _both_skipped("duckdb is not installed; the boot rows need it.")
    exe = console_script()
    if exe is None:
        return _both_skipped(
            "The corpus-kb console script is not beside this interpreter or on PATH;"
            " the boot rows need it."
        )
    from corpus_kb._setup.setup_duckdb import preinstall_extensions

    if preinstall_extensions() != 0:
        return _both_skipped("The fts extension cannot download offline; the boot rows need it.")
    try:
        base_port = pick_base_port(BOOT_RUNS)
    except RuntimeError as exc:
        return _both_skipped(str(exc))

    samples: list[float] = []
    last_proc: Popen[Any] | None = None
    for offset in range(BOOT_RUNS):
        with tempfile.TemporaryDirectory(prefix="probe-boot-", ignore_cleanup_errors=True) as tmp:
            ready_ms, proc = one_boot(exe, Path(tmp), base_port + offset)
            if ready_ms is None or proc is None:
                terminate_tree(proc)
                return _both_skipped(f"The engine did not serve within {READY_DEADLINE_S:g} s.")
            samples.append(ready_ms)
            last_proc = proc
            if offset < BOOT_RUNS - 1:
                terminate_tree(proc)
                time.sleep(_SETTLE_S)
    idle = _idle_watch(last_proc)
    terminate_tree(last_proc)
    return {
        "boot_to_first_use": {
            "degraded_boot_to_first_use_ms_band": stable_band(samples, BOOT_MS_EDGES),
            "runs": BOOT_RUNS,
            "poll": "GET /api/ingest/status",
            "embedder_host": "dead-loopback-port",
            "source": "subprocess-degraded-boot",
        },
        "idle_engine": idle,
    }


def _idle_watch(proc: Popen[Any] | None) -> dict[str, Any]:
    """60 s of silence: CPU share and resident memory of the engine."""
    if proc is None:
        return skip("No engine process stayed up, so the idle rows did not run.")
    try:
        import psutil
    except ImportError:
        return skip("psutil is not installed; the idle rows need it.")
    engine = _engine_process(psutil, proc.pid)
    if engine is None:
        return skip("The engine process was gone before the idle watch started.")
    cpu: list[float] = []
    rss: list[float] = []
    engine.cpu_percent(interval=None)  # prime the counter
    for _ in range(IDLE_SAMPLES):
        cpu.append(engine.cpu_percent(interval=IDLE_WINDOW_S / IDLE_SAMPLES))
        rss.append(engine.memory_info().rss / (1024.0 * 1024.0))
    return {
        "idle_cpu_pct_band": stable_band(cpu, IDLE_CPU_PCT_EDGES),
        "idle_rss_mb_band": stable_band(rss, IDLE_RSS_MB_EDGES),
        "window_s": IDLE_WINDOW_S,
        "samples": IDLE_SAMPLES,
        "source": "psutil-idle-window",
    }


def _engine_process(psutil_mod: Any, pid: int) -> psutil.Process | None:
    """The engine process: the largest resident descendant of the launch.

    The console-script launcher chain holds several shim processes (each
    a few MB); the real engine is the python interpreter with the server
    tree resident, so the largest descendant wins. With no children the
    launcher itself is the engine.
    """
    try:
        proc = psutil_mod.Process(pid)
        tree = proc.children(recursive=True)
        if not tree:
            return proc
        return max(tree, key=lambda item: item.memory_info().rss)
    except psutil_mod.Error:
        return None


def _both_skipped(reason: str) -> dict[str, Any]:
    """The matched skip pair for a machine where the boot lane cannot run."""
    return {"boot_to_first_use": skip(reason), "idle_engine": skip(reason)}
