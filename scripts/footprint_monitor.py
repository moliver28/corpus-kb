#!/usr/bin/env python3
"""Stage runner + tree sampler for the footprint probe (design F0).

The sampler is what makes 'processes started' a real number: it polls
the running command's tree instead of trusting the post-exit residue.
StageRun carries one finished command's timing, exit code, and bounded
output tails.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from footprint_lib import (
    REPO_ROOT,
    _safe_cmdline,
    children_pids,
    is_corpus_process,
    is_pip_install,
    tree_outbound_requests,
    venv_python,
)

SAMPLE_INTERVAL_S = 0.5


class StageMonitor(threading.Thread):
    """Polls one running command's tree until stop() — the sampler."""

    def __init__(self, root_pid: int) -> None:
        super().__init__(daemon=True, name=f"footprint-monitor-{root_pid}")
        self._root_pid = root_pid
        self._halt = threading.Event()
        self.max_tree_size = 0
        self.pip_invocations = 0
        self.corpus_processes = 0
        self.corpus_matches: list[str] = []
        self.outbound: dict[str, dict[str, int]] = {}

    def _sample_once(self) -> None:
        pids = children_pids(self._root_pid)
        self.max_tree_size = max(self.max_tree_size, len(pids))
        pip = 0
        corpus = 0
        for proc in _processes(pids):
            cmdline = _safe_cmdline(proc)
            if is_pip_install(cmdline):
                pip += 1
            if is_corpus_process(cmdline):
                corpus += 1
                if len(self.corpus_matches) < 5:
                    self.corpus_matches.append(" ".join(cmdline)[:160])
            for conn in tree_outbound_requests([proc.pid]):
                self.outbound[f"{conn['ip']}:{conn['port']}"] = conn
        self.pip_invocations = max(self.pip_invocations, pip)
        self.corpus_processes = max(self.corpus_processes, corpus)

    def run(self) -> None:
        while not self._halt.is_set():
            self._sample_once()
            self._halt.wait(SAMPLE_INTERVAL_S)

    def stop(self) -> None:
        self._halt.set()
        self.join(timeout=5.0)
        self._sample_once()


def _processes(pids: list[int]) -> list[psutil.Process]:
    out = []
    for pid in pids:
        try:
            out.append(psutil.Process(pid))
        except psutil.NoSuchProcess:
            continue
    return out


class StageRun:
    """One finished corpus-kb command: timing, exit, bounded output."""

    def __init__(
        self,
        name: str,
        seconds: float,
        exit_code: int,
        stdout_tail: str,
        stderr_tail: str,
        pid: int,
    ) -> None:
        self.name = name
        self.seconds = seconds
        self.exit_code = exit_code
        self.stdout_tail = stdout_tail
        self.stderr_tail = stderr_tail
        self.pid = pid


def run_command(
    name: str,
    cmd: list[str],
    env: dict[str, str],
    cwd: Path,
    timeout_s: float = 2400.0,
    monitor: bool = False,
    confirm_stdin: bool = False,
) -> tuple[StageRun, StageMonitor | None]:
    """Run one leg command to completion; optional tree sampler.

    `confirm_stdin` feeds one `y` line: the duckdb setup path asks one
    covering confirmation (setup_duckdb) and a closed stdin would abort
    the run the leg is meant to measure.
    """
    start = time.monotonic()
    proc = subprocess.Popen(  # noqa: S603 — fixed argv, no shell
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.PIPE if confirm_stdin else subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    sampler: StageMonitor | None = None
    if monitor:
        sampler = StageMonitor(proc.pid)
        sampler.start()
    try:
        fed = "y\n" if confirm_stdin else None
        out, err = proc.communicate(input=fed, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        run = StageRun(name, time.monotonic() - start, 124, _tail(out), _tail(err), proc.pid)
        return run, sampler
    if sampler is not None:
        sampler.stop()
    run = StageRun(name, time.monotonic() - start, proc.returncode, _tail(out), _tail(err), proc.pid)
    return run, sampler


def _tail(text: str | None, lines: int = 12) -> str:
    if not text:
        return ""
    kept = text.strip().splitlines()[-lines:]
    return "\n".join(kept)


__all__ = [
    "StageMonitor",
    "StageRun",
    "build_wheel",
    "install_wheel",
    "persisting_corpus_processes",
    "run_command",
]


def build_wheel(dist_dir: Path) -> Path:
    """Build the repo wheel once; every leg installs this exact file."""
    run, _ = run_command(
        "build-wheel",
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(dist_dir), "."],
        env=os.environ.copy(),
        cwd=REPO_ROOT,
        timeout_s=1200.0,
    )
    if run.exit_code != 0:
        raise SystemExit(f"wheel build failed ({run.exit_code}):\n{run.stderr_tail}")
    wheels = sorted(dist_dir.glob("corpus_kb-*.whl"))
    if not wheels:
        raise SystemExit("wheel build produced no corpus_kb wheel")
    return wheels[-1]


def install_wheel(
    wheel: Path,
    extras: str,
    venv_dir: Path,
    env: dict[str, str],
    work_dir: Path,
) -> StageRun:
    """The measured stage: `pip install "<wheel>[extras]"` in the venv."""
    target = f"{wheel}[{extras}]"
    run, _ = run_command(
        "install",
        [str(venv_python(venv_dir)), "-m", "pip", "install", target],
        env=env,
        cwd=work_dir,
        monitor=True,
    )
    return run


def persisting_corpus_processes(exclude_dir: str) -> list[str]:
    """Cmdlines of corpus-kb processes alive RIGHT NOW system-wide,
    excluding anything under `exclude_dir` (the probe's own scratch
    tree: its paths carry the signal string without being programs)."""
    mine = os.getpid()
    out: list[str] = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        cmdline = proc.info.get("cmdline") or []
        joined = " ".join(cmdline)
        if not joined or exclude_dir in joined:
            continue
        if not is_corpus_process(cmdline):
            continue
        if proc.info.get("pid") == mine:
            continue
        out.append(joined[:160])
        if len(out) >= 10:
            break
    return out
