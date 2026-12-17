"""Unit surface for the probe's boot spawn mechanics and boot rows.

The degraded boot rows run the REAL spawn path only inside ``poe
boot-latency`` and the probe itself (a suite run must not boot three
engines per leg), so the mechanics get direct tests here: the console
script resolution, the port scan, the ready poll against a live local
HTTP listener, one real engine boot, and the boot-row guards with
faked spawn helpers. The idle watch runs against a fake process tree
shaped like the launcher chain (shim, shim, engine).
"""

from __future__ import annotations

import http.server
import subprocess
import sys
import threading
import time
import types

import pytest

from corpus_kb._setup.probe import bootprocess, bootrows


def test_console_script_prefers_the_interpreter_side(tmp_path, monkeypatch) -> None:
    """The launcher beside this interpreter wins over PATH.

    The production layout mirrors the interpreter's directory, so the
    test derives the launcher name from os.name exactly as the code
    does (corpus-kb.exe on Windows, corpus-kb on POSIX).
    """
    launcher = "corpus-kb.exe" if bootprocess.os.name == "nt" else "corpus-kb"
    local = tmp_path / launcher
    local.write_bytes(b"")
    monkeypatch.setattr(bootprocess.sys, "executable", str(tmp_path / launcher))
    monkeypatch.setattr(
        type(bootprocess.Path(sys.executable)), "is_file", lambda self: str(self) == str(local)
    )
    monkeypatch.setattr(bootprocess.shutil, "which", lambda name: "from-path")
    assert bootprocess.console_script() == str(local)
    monkeypatch.setattr(type(bootprocess.Path(sys.executable)), "is_file", lambda self: False)
    assert bootprocess.console_script() == "from-path"
    monkeypatch.setattr(bootprocess.shutil, "which", lambda name: None)
    assert bootprocess.console_script() is None


def test_pick_base_port_returns_a_refusing_range() -> None:
    """The scan finds a run of dead ports."""
    base = bootprocess.pick_base_port(2)
    assert base >= 1024
    for port in (base, base + 1):
        with bootprocess.socket.socket() as sock:
            sock.settimeout(0.2)
            assert sock.connect_ex(("127.0.0.1", port)) != 0


def test_poll_ready_returns_milliseconds_from_a_live_listener() -> None:
    """A 200 on the status route ends the poll with a positive measure."""

    class _Status(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Status)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        elapsed = bootprocess.poll_ready(server.server_address[1], time.perf_counter())
        assert elapsed > 0.0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_poll_ready_raises_timeout_on_a_dead_port(monkeypatch) -> None:
    """A dead port past the deadline raises TimeoutError for the skip."""
    monkeypatch.setattr(bootprocess, "READY_DEADLINE_S", 0.2)
    with pytest.raises(TimeoutError):
        bootprocess.poll_ready(1, time.perf_counter())


def test_terminate_tree_tolerates_none() -> None:
    """A None process (nothing booted) is a no-op."""
    bootprocess.terminate_tree(None)


def test_terminate_tree_waits_a_real_process() -> None:
    """A real child process terminates and the wait returns."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    bootprocess.terminate_tree(proc)
    assert proc.returncode is not None


def test_terminate_tree_survives_a_stuck_wait(monkeypatch) -> None:
    """A child that ignores the first wait gets killed, then waits again.

    The stub models both OS paths: the POSIX production path calls
    terminate() first, the Windows path runs taskkill through
    subprocess.run and then kill().
    """
    import types

    waits = {"n": 0, "killed": False, "terminated": False}

    class _StuckChild:
        pid = 999999

        def terminate(self) -> None:
            waits["terminated"] = True

        def wait(self, timeout=None):
            waits["n"] += 1
            if waits["n"] == 1:
                raise subprocess.TimeoutExpired(cmd="fake", timeout=15)
            return 0

        def kill(self) -> None:
            waits["killed"] = True

    child = _StuckChild()
    monkeypatch.setattr(
        bootprocess.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0)
    )
    bootprocess.terminate_tree(child)
    assert waits["n"] == 2
    assert waits["killed"] is True, "the TimeoutExpired fallback kills and waits again"
    if bootprocess.os.name != "nt":
        assert waits["terminated"] is True, "the POSIX path terminates before waiting"


def test_one_boot_reports_none_when_the_boot_times_out(tmp_path, monkeypatch) -> None:
    """A boot past the deadline reports None (and returns the process)."""

    class _FakeProc:
        pid = 123456

        def wait(self, timeout=None):
            return 0

    def _timeout(port: int, started: float) -> float:
        raise TimeoutError("deadline")

    monkeypatch.setattr(bootprocess, "poll_ready", _timeout)
    monkeypatch.setattr(
        bootprocess.subprocess,
        "Popen",
        lambda *a, **k: _FakeProc(),
    )
    ready_ms, proc = bootprocess.one_boot("corpus-kb", tmp_path, 8954)
    assert ready_ms is None
    assert proc is not None


def test_one_boot_times_a_real_degraded_engine(tmp_path) -> None:
    """One real degraded boot on a scratch store serves within the deadline.

    This is the suite's one honest boot: the same spawn-poll path the
    probe row and the boot-latency gate measure, minus the idle watch.
    """
    port = bootprocess.pick_base_port(1)
    ready_ms, proc = bootprocess.one_boot(bootprocess.console_script(), tmp_path, port)
    try:
        assert ready_ms is not None and ready_ms > 0.0
        assert proc is not None
    finally:
        bootprocess.terminate_tree(proc)


class _FakePsutilError(Exception):
    """The psutil.Error stand-in for the fake module."""


def _fake_psutil_module(tree: dict[int, tuple[str, float, list[int]]]):
    """A psutil stand-in: pid -> (name, rss_mb, child pids)."""

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def children(self, recursive: bool = False) -> list[_FakeProc]:
            direct = [_FakeProc(cid) for cid in tree.get(self.pid, ())[2]]
            if not recursive:
                return direct
            nested = [child.children(recursive=True) for child in direct]
            return direct + [descendant for group in nested for descendant in group]

        def memory_info(self):
            return types.SimpleNamespace(rss=int(tree[self.pid][1] * 1024 * 1024))

        def cpu_percent(self, interval=None) -> float:
            return 0.0

    return types.SimpleNamespace(Process=lambda pid: _FakeProc(pid), Error=_FakePsutilError)


def test_engine_process_picks_the_largest_resident_descendant() -> None:
    """The shim chain loses to the real engine (the 135 MB interpreter)."""
    module = _fake_psutil_module(
        {1: ("corpus-kb.exe", 6, [2]), 2: ("python.exe", 6, [3]), 3: ("python.exe", 135, [])}
    )
    engine = bootrows._engine_process(module, 1)
    assert engine is not None
    assert engine.pid == 3


def test_engine_process_falls_back_to_the_launcher() -> None:
    """With no children the launcher itself is the engine."""
    module = _fake_psutil_module({1: ("corpus-kb.exe", 6, [])})
    engine = bootrows._engine_process(module, 1)
    assert engine is not None
    assert engine.pid == 1


def test_engine_process_gone_reports_none() -> None:
    """A dead engine reports None and the idle row skips."""
    module = _fake_psutil_module({})
    module.Process = lambda pid: (_ for _ in ()).throw(module.Error("gone"))
    assert bootrows._engine_process(module, 1) is None


def test_idle_watch_bands_a_stable_fake_engine(monkeypatch) -> None:
    """Six tight idle samples band; the row shape holds."""

    class _FakeEngine:
        def cpu_percent(self, interval=None) -> float:
            return 0.4

        def memory_info(self):
            return types.SimpleNamespace(rss=150 * 1024 * 1024)

    monkeypatch.setattr(bootrows, "_engine_process", lambda mod, pid: _FakeEngine())
    row = bootrows._idle_watch(type("P", (), {"pid": 1})())
    assert row["idle_cpu_pct_band"] == "b0_0.5"
    assert row["idle_rss_mb_band"] == "b128_256"
    assert row["samples"] == bootrows.IDLE_SAMPLES


def test_idle_watch_skips_a_gone_engine(monkeypatch) -> None:
    """A vanished engine skips the idle row instead of guessing."""
    monkeypatch.setattr(bootrows, "_engine_process", lambda mod, pid: None)
    row = bootrows._idle_watch(type("P", (), {"pid": 1})())
    assert row["status"] == "skipped"


def test_boot_rows_skip_when_duckdb_is_absent(monkeypatch) -> None:
    """No duckdb: both rows record the same honest skip."""
    monkeypatch.setitem(sys.modules, "duckdb", None)
    rows = bootrows.boot_rows()
    assert rows["boot_to_first_use"]["status"] == "skipped"
    assert rows["idle_engine"]["status"] == "skipped"
    assert "duckdb" in rows["boot_to_first_use"]["reason"]


def test_boot_rows_skip_when_the_setup_stack_fails(monkeypatch) -> None:
    """An offline fts pre-install skips the boot lane honestly."""
    import types as _types

    monkeypatch.setitem(sys.modules, "duckdb", _types.ModuleType("duckdb"))
    monkeypatch.setattr(bootrows, "console_script", lambda: "corpus-kb")
    monkeypatch.setattr("corpus_kb._setup.setup_duckdb.preinstall_extensions", lambda: 1)
    rows = bootrows.boot_rows()
    assert rows["boot_to_first_use"]["status"] == "skipped"
    assert "fts" in rows["boot_to_first_use"]["reason"]


def test_boot_rows_skip_when_no_port_range_is_free(monkeypatch) -> None:
    """A busy port range skips the lane with the scan's reason."""
    import types as _types

    monkeypatch.setitem(sys.modules, "duckdb", _types.ModuleType("duckdb"))
    monkeypatch.setattr(bootrows, "console_script", lambda: "corpus-kb")
    monkeypatch.setattr("corpus_kb._setup.setup_duckdb.preinstall_extensions", lambda: 0)

    def _no_ports(count: int) -> int:
        raise RuntimeError("No free port range for the boot rows.")

    monkeypatch.setattr(bootrows, "pick_base_port", _no_ports)
    rows = bootrows.boot_rows()
    assert rows["boot_to_first_use"]["status"] == "skipped"
    assert "port" in rows["boot_to_first_use"]["reason"]
