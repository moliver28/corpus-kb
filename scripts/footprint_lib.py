#!/usr/bin/env python3
"""Process and baseline mechanics for the footprint probe (design F0).

psutil-backed process-tree facts (tree snapshot, pip-install and
corpus-process classifiers, listening ports, outbound connection
audit, RSS), fresh-venv helpers, and the baseline load + verdict. The
staged sampler lives in footprint_monitor.py; leg flows live in
footprint_bare.py, footprint_present.py, and footprint_idle.py.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINES_PATH = REPO_ROOT / "scripts" / "quality-baselines.json"

CORPUS_SIGNALS = ("corpus-kb", "corpus_kb")
PIP_INSTALL_INDEX_HOSTS = ("pypi.org", "files.pythonhosted.org")
#: github.com serves the 302; release-assets.githubusercontent.com is
#: the redirect target as of 2026-12 (objects kept for the older shape).
SPACY_MODEL_HOSTS = ("github.com", "objects.githubusercontent.com",
                     "release-assets.githubusercontent.com")
#: DuckDB INSTALL ignores proxy variables (duckdb issues 22497, 3836):
#: declared direct egress, measured as such, never a silent pass.
DUCKDB_EXTENSION_HOST = "extensions.duckdb.org"


def _tree_processes(pids: list[int]) -> list[psutil.Process]:
    out = []
    for pid in pids:
        try:
            out.append(psutil.Process(pid))
        except psutil.NoSuchProcess:
            continue
    return out


def declared_ips(hosts: set[str]) -> set[str]:
    """Every address the declared host names resolve to right now."""
    import socket

    ips: set[str] = set()
    for host in hosts:
        try:
            for info in socket.getaddrinfo(host, None):
                ips.add(str(info[4][0]))
        except OSError:
            continue
    return ips


def foreign_tree_requests(conns: list[dict[str, int]], allowed: set[str]) -> list[dict[str, int]]:
    """Tree conns to addresses outside the declared hosts (bypasses)."""
    return [conn for conn in conns if str(conn["ip"]) not in allowed]


def command_chain_length() -> int:
    """Processes one console-script command occupies at rest: POSIX one
    (the shebang execs the interpreter in place); Windows three (the
    .exe launcher -> the venv python shim -> the base interpreter, as
    measured on a uv venv)."""
    return 3 if sys.platform == "win32" else 1


def children_pids(root_pid: int) -> list[int]:
    """The process and all descendants; tolerate early exits."""
    try:
        parent = psutil.Process(root_pid)
        kids = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        return []
    return [parent.pid] + [kid.pid for kid in kids]


def _safe_cmdline(proc: psutil.Process) -> list[str]:
    try:
        return proc.cmdline()
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return []


def is_corpus_process(cmdline: list[str]) -> bool:
    """True when a command line RUNS corpus-kb: a pip install of the
    wheel is not one, and neither is a command that merely NAMES the
    wheel file (the file name carries the signal string)."""
    if is_pip_install(cmdline):
        return False
    joined = " ".join(cmdline)
    if ".whl" in joined:
        return False
    return any(signal in joined for signal in CORPUS_SIGNALS)


def is_pip_install(cmdline: list[str]) -> bool:
    """True for pip-install-looking command lines."""
    joined = " ".join(cmdline)
    return "pip" in joined and "install" in joined


def tree_snapshot(pids: list[int]) -> list[dict[str, object]]:
    """pid, name, first cmdline token, exe for each tree member."""
    rows: list[dict[str, object]] = []
    for proc in _tree_processes(pids):
        cmdline = _safe_cmdline(proc)
        if not cmdline:
            continue
        try:
            rows.append({"pid": proc.pid, "name": proc.name(),
                         "cmd0": cmdline[0], "exe": proc.exe()})
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return rows


def tree_listening_ports(pids: list[int]) -> list[int]:
    """TCP listen ports held by tree members."""
    ports: set[int] = set()
    for proc in _tree_processes(pids):
        try:
            for conn in proc.net_connections(kind="inet"):
                if (
                    conn.status == psutil.CONN_LISTEN
                    and conn.laddr
                    and len(conn.laddr) == 2
                ):
                    ports.add(int(conn.laddr[1]))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return sorted(ports)


def tree_outbound_requests(pids: list[int]) -> list[dict[str, int]]:
    """Non-loopback TCP conns (established or opening) from tree members."""
    import socket

    rows: list[dict[str, int]] = []
    for proc in _tree_processes(pids):
        try:
            for conn in proc.net_connections(kind="inet"):
                raddr = conn.raddr
                if conn.type != socket.SOCK_STREAM or not raddr or len(raddr) != 2:
                    continue
                ip = str(raddr[0])  # psutil >= 7 returns plain tuples
                if ip.startswith("127.") or ip == "::1":
                    continue
                rows.append({"pid": proc.pid, "port": int(raddr[1]), "ip": ip})
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return rows


def tree_rss_bytes(pids: list[int]) -> int:
    """Resident bytes summed over live tree members."""
    total = 0
    for proc in _tree_processes(pids):
        try:
            total += int(proc.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return total


def venv_python(venv_dir: Path) -> Path:
    """The fresh venv's interpreter path."""
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def venv_corpus_kb(venv_dir: Path) -> Path:
    """The fresh venv's console-script path for corpus-kb."""
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "corpus-kb.exe"
    return venv_dir / "bin" / "corpus-kb"


def venv_site_packages(venv_dir: Path) -> Path:
    """The fresh venv's site-packages dir (first match wins)."""
    for candidate in sorted(venv_dir.rglob("site-packages")):
        if candidate.is_dir():
            return candidate
    return venv_dir / "site-packages"


def create_venv(venv_dir: Path) -> None:
    """A plain empty venv (no packages) for one leg."""
    subprocess.run(  # noqa: S603 — fixed argv, no shell
        [sys.executable, "-m", "venv", str(venv_dir)],
        check=True,
        capture_output=True,
        text=True,
    )


def kill_tree(root_pid: int) -> None:
    """Kill a process and its descendants (Windows venv launchers leave
    a python child holding the venv when only the parent dies)."""
    for pid in children_pids(root_pid):
        try:
            psutil.Process(pid).kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def load_footprint_block() -> dict[str, int]:
    """The gated ceilings under the `footprint` baselines block."""
    data = json.loads(BASELINES_PATH.read_text(encoding="utf-8"))
    block = data.get("footprint")
    if not isinstance(block, dict):
        raise SystemExit("footprint block missing from scripts/quality-baselines.json")
    return {str(key): int(value) for key, value in block.items()}


def verdict_for(row: str, value: int, ceiling: int) -> str:
    """PASS/FAIL for one row; `_max` rows are ceilings, rest are exact."""
    if row.endswith("_max"):
        return "PASS" if value <= ceiling else "FAIL"
    return "PASS" if value == ceiling else "FAIL"


__all__ = [
    "BASELINES_PATH",
    "DUCKDB_EXTENSION_HOST",
    "PIP_INSTALL_INDEX_HOSTS",
    "REPO_ROOT",
    "SPACY_MODEL_HOSTS",
    "children_pids",
    "command_chain_length",
    "create_venv",
    "kill_tree",
    "declared_ips",
    "foreign_tree_requests",
    "is_corpus_process",
    "is_pip_install",
    "load_footprint_block",
    "tree_listening_ports",
    "tree_outbound_requests",
    "tree_rss_bytes",
    "tree_snapshot",
    "venv_corpus_kb",
    "venv_python",
    "venv_site_packages",
    "verdict_for",
]
