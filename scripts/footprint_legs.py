#!/usr/bin/env python3
"""The BARE leg of the footprint probe (design F0) + shared leg kit.

BARE: nothing present. A fake `ollama` binary sits on PATH (logs argv,
exits 1); a recording proxy answers 502 for every host except the
package index; the leg installs the wheel, runs setup, start, one
ingest, and one search, and records per-stage process tree, listening
ports, file deltas (working folder, temp, home, drive root), bytes,
seconds, and outbound hosts. `CORPUS_KB_UI_OPEN=0` guards the run; one
variant start without the guard is decision E8's measurement.
"""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import footprint_lib as flib
import footprint_scan as fscan
from footprint_monitor import StageMonitor, StageRun, persisting_corpus_processes, run_command
import footprint_server as fsrv
from footprint_proxy import RecordingProxy, spawn_proxy
from footprint_stub import write_fake_ollama

INSTALL_EXTRAS = "duckdb,ui"
SETUP_ALLOWED = set(flib.PIP_INSTALL_INDEX_HOSTS) | {flib.DUCKDB_EXTENSION_HOST}
INGEST_ALLOWED = set(flib.PIP_INSTALL_INDEX_HOSTS) | set(flib.SPACY_MODEL_HOSTS)


class LegContext:
    """One leg's scratch layout + row/report accumulators.

    The leg dir carries a run timestamp: every run measures a FRESH
    machine (empty venv, empty store), never the residue of the last
    attempt, and a locked venv from a killed run cannot block the next.
    """

    def __init__(self, name: str, scratch: Path, port: int) -> None:
        self.name = name
        self.port = port
        stamp = datetime.now().strftime("%H%M%S")
        self.leg_dir = scratch / f"{name}-{stamp}"
        self.home_dir = self.leg_dir / "home"
        self.work_dir = self.leg_dir / "work"
        self.venv_dir = self.leg_dir / "venv"
        self.bin_dir = self.leg_dir / "bin"
        self.logs_dir = self.leg_dir / "work" / "logs"
        self.dist_dir = scratch / "dist"
        for directory in (self.home_dir, self.work_dir, self.bin_dir, self.logs_dir, self.dist_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.config_path = self.work_dir / "config.yaml"
        self.server_pid = 0
        self.rows: dict[str, int] = {}
        self.report: dict[str, object] = {"leg": name, "stages": {}, "notes": []}

    def row(self, key: str, value: int) -> None:
        self.rows[key] = int(value)
        self.report.setdefault("rows", {})[key] = int(value)

    def note(self, text: str) -> None:
        self.report["notes"].append(text)

    def stage(self, run: StageRun, monitor: StageMonitor | None) -> None:
        self.report["stages"][run.name] = {
            "seconds": round(run.seconds, 3),
            "exit": run.exit_code,
            "stdout_tail": run.stdout_tail,
            "stderr_tail": run.stderr_tail,
            "monitor": {
                "max_tree": monitor.max_tree_size if monitor else None,
                "pip_invocations": monitor.pip_invocations if monitor else None,
                "corpus_processes": monitor.corpus_processes if monitor else None,
                "outbound": monitor.outbound if monitor else {},
            },
        }


def run_leg_stage(
    ctx: LegContext,
    name: str,
    cmd: list[str],
    proxy_url: str | None,
    ui_open_zero: bool = True,
    confirm_stdin: bool = False,
) -> tuple[StageRun, StageMonitor | None]:
    """One named stage under the leg environment, sampled."""
    full_env = fsrv.child_env(
        ctx.config_path, [ctx.bin_dir], proxy_url, ui_open_zero, ctx.home_dir
    )
    run, sampler = run_command(
        name, cmd, full_env, ctx.work_dir, monitor=True, confirm_stdin=confirm_stdin
    )
    ctx.stage(run, sampler)
    return run, sampler


def install_wheel_stage(ctx: LegContext, wheel: Path, extras: str, proxy_url: str) -> None:
    """The measured install stage + the windows magic fixup bootstrap."""
    flib.create_venv(ctx.venv_dir)
    cmd = [
        str(flib.venv_python(ctx.venv_dir)),
        "-m",
        "pip",
        "install",
        f"{wheel}[{extras}]",
    ]
    run, monitor = run_leg_stage(ctx, "install", cmd, proxy_url)
    if run.exit_code != 0:
        raise SystemExit(f"{ctx.name} install stage failed (exit {run.exit_code}):\nstdout:\n{run.stdout_tail}\nstderr:\n{run.stderr_tail}")
    # The budget row is 'the install leaves nothing running': count
    # corpus-kb processes still alive after pip exits (pip's build
    # children exit with it and were never services).
    matches = persisting_corpus_processes(str(ctx.leg_dir))
    ctx.report[f"{ctx.name}_install_persistent_matches"] = matches
    ctx.row(f"{ctx.name}_install_processes_started", len(matches))


def windows_magic_fixup(ctx: LegContext) -> None:
    """Declared runner bootstrap (windows only, like the CI bench leg):
    unstructured's pure python-magic shadows python-magic-bin's libmagic
    loader. Recorded, never gated — not part of any measured stage."""
    if sys.platform != "win32":
        return
    cmd = [
        str(flib.venv_python(ctx.venv_dir)),
        "-m",
        "pip",
        "install",
        "--force-reinstall",
        "--no-deps",
        "python-magic-bin",
    ]
    run, _monitor = run_leg_stage(ctx, "magic-fixup", cmd, None)
    ctx.note(f"windows magic fixup exit {run.exit_code} (declared bootstrap)")


def foreign_host_count(
    proxy: RecordingProxy, allowed: set[str], baseline: set[str] | None = None
) -> int:
    """Hosts the proxy saw since `baseline` outside `allowed`.

    The stage caller snapshots `frozenset(proxy.recorder.seen)` before
    its stage; without the baseline the cumulative log would double-
    count earlier stages' declared hosts against this stage's list.
    """
    seen = set(proxy.recorder.seen)
    if baseline:
        seen -= set(baseline)
    return len({host for host in seen if host not in allowed})


def start_server_stage(
    ctx: LegContext, ui_open_zero: bool, label: str = "start"
) -> tuple[subprocess.Popen[bytes], float]:
    """Start the leg server; first-answer timing + tree facts."""
    env = fsrv.child_env(
        ctx.config_path, [ctx.bin_dir], None, ui_open_zero, ctx.home_dir
    )
    proc, _stub = fsrv.start_server(
        ctx.venv_dir, ctx.config_path, env, ctx.work_dir, ctx.port
    )
    ctx.server_pid = proc.pid  # tracked before anything can raise
    seconds, answer = fsrv.wait_for_first_answer(ctx.config_path, ctx.home_dir)
    ctx.report["stages"][label] = {"seconds_to_first_answer": round(seconds, 2)}
    if label == "start":
        ctx.report["server_identity"] = answer
    time.sleep(2.0)
    pids = flib.children_pids(proc.pid)
    ctx.report[f"{label}_tree"] = flib.tree_snapshot(pids)
    ctx.report[f"{label}_listening"] = flib.tree_listening_ports(pids)
    ctx.report[f"{label}_outbound"] = flib.tree_outbound_requests(pids)
    ctx.server_pid = proc.pid
    return proc, seconds


def expected_ports(ctx: LegContext) -> set[int]:
    """The ports the start stage may hold: http + (windows) socket."""
    ports = {ctx.port}
    if sys.platform == "win32":
        ports.add(ctx.port + 1000)
    return ports


def chunks_stored(stdout: str) -> int:
    """The chunks= figure from an ingest envelope tail (0 when absent)."""
    for token in stdout.split():
        if token.startswith('chunks='):
            try:
                return int(token.removeprefix('chunks='))
            except ValueError:
                return 0
    return 0


def ingest_gate(ctx: 'LegContext', run: StageRun) -> int:
    """The stored-or-degraded contract (docker-smoke semantics): exit
    0 or the honest partial 1 both pass when the chunks stored — zero
    vectors (the fake ollama refuses) read partial by design. Returns
    the chunk count and records it as a row."""
    chunks = chunks_stored(run.stdout_tail)
    if run.exit_code not in (0, 1) or chunks < 1:
        raise SystemExit(
            f'{ctx.name} ingest stage failed (exit {run.exit_code}, '
            f'chunks {chunks}):' + chr(92) + 'n' + run.stdout_tail
        )
    ctx.row(f'{ctx.name}_ingest_chunks_stored', chunks)
    return chunks


def extra_children(monitor: StageMonitor | None) -> int:
    """Tree members beyond the launcher-to-interpreter command chain.

    Anything past the chain is a process the command actually spawned
    (a browser tab under decision E8, a helper binary, a pip call).
    """
    if monitor is None:
        return 0
    return max(0, monitor.max_tree_size - flib.command_chain_length())


def corpus_count(pids: list[int]) -> int:
    """Tree members that look like corpus-kb processes."""
    import psutil

    count = 0
    for pid in pids:
        try:
            if flib.is_corpus_process(psutil.Process(pid).cmdline()):
                count += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return count


def stop_stale_server(ctx: LegContext) -> None:
    """Stop the leg's tracked server by killing its whole tree."""
    if not ctx.server_pid:
        return
    flib.kill_tree(ctx.server_pid)
    ctx.server_pid = 0


__all__ = [
    "INSTALL_EXTRAS", "LegContext", "chunks_stored", "corpus_count",
    "declared_ips", "expected_ports", "extra_children", "foreign_host_count",
    "ingest_gate", "install_wheel_stage", "run_leg_stage", "setup_stage",
    "start_server_stage", "stop_stale_server", "windows_magic_fixup",
]
