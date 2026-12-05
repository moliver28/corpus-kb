#!/usr/bin/env python3
"""Leg plumbing for the footprint probe: config, env, wheel, server.

One leg = one fresh venv + one built wheel + one working folder + one
config. This module owns the pieces every leg shares: the leg config
file, the child-process environment (proxy variables, fake-ollama PATH,
CORPUS_KB_CONFIG), the wheel build, the measured install stage, and the
server lifecycle with its first-answer wait through the reserved
``server_info`` socket identity (scripts/footprint_lib.py helpers).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

from footprint_lib import create_venv, venv_corpus_kb, venv_python
from footprint_monitor import StageRun, run_command

DEFAULT_EMBED_MODEL = "qwen3-embedding:4b"
DEFAULT_EMBED_DIMS = 2560


def write_leg_config(
    work_dir: Path,
    port: int,
    dsn: Path,
    stub_port: int | None,
    model: str = DEFAULT_EMBED_MODEL,
    dims: int = DEFAULT_EMBED_DIMS,
) -> Path:
    """The leg's config.yaml: duckdb store, one port, stub host."""
    lines = [
        "database:",
        "  backend: duckdb",
        f"  connection_string: duckdb:///{dsn.as_posix()}",
        "server:",
        f"  port: {port}",
        "  host: 127.0.0.1",
        "embedding:",
        f"  model: {model}",
        f"  dimensions: {dims}",
    ]
    if stub_port is not None:
        lines.append(f"  base_url: http://127.0.0.1:{stub_port}")
    lines += ["ui:", "  enabled: true"]
    path = work_dir / "config.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def child_env(
    config_path: Path,
    bin_dirs: list[Path],
    proxy_url: str | None,
    ui_open_zero: bool,
    home_dir: Path | None = None,
) -> dict[str, str]:
    """One leg command's environment; `home_dir` redirects the user
    profile into the leg scratch (a fresh machine's home; the real
    profile is never touched)."""
    env = os.environ.copy()
    if home_dir is not None:
        home_str = str(home_dir)
        env["HOME"] = home_str
        env["USERPROFILE"] = home_str
        drive, tail = os.path.splitdrive(home_str)
        if drive:
            env["HOMEDRIVE"] = drive
            env["HOMEPATH"] = tail
        env["LOCALAPPDATA"] = str(home_dir / "AppData" / "Local")
        env["APPDATA"] = str(home_dir / "AppData" / "Roaming")
    prefix = os.pathsep.join(str(d) for d in bin_dirs)
    env["PATH"] = prefix + os.pathsep + env.get("PATH", "")
    env["CORPUS_KB_CONFIG"] = str(config_path)
    if proxy_url:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[key] = proxy_url
    else:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env.pop(key, None)
    loopback = "127.0.0.1,localhost,::1"
    env["NO_PROXY"] = loopback
    env["no_proxy"] = loopback
    if ui_open_zero:
        env["CORPUS_KB_UI_OPEN"] = "0"
    else:
        env.pop("CORPUS_KB_UI_OPEN", None)
    return env


def port_bindable(port: int) -> bool:
    """True when 127.0.0.1:port accepts a bind right now. Windows
    reserves dynamic port ranges (Hyper-V/WSL): a bind inside one fails
    with Errno 13 the moment the server starts, so the probe
    pre-validates its base port and never lands a leg on one."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        # SO_REUSEADDR on the check socket: a plain bind-close leaves the
        # port poisoned for the next binder on Windows (WSAEACCES for
        # minutes), which would fail the very server this check guards.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_base_port(start: int, legs: int = 3) -> int:
    """The first base port whose per-leg port pairs all bind: each leg
    takes base+offset for HTTP and (on Windows) base+offset+1000 for
    its JSON-RPC socket, so every candidate port must bind."""
    candidate = start
    while candidate < start + 400:
        ports = [candidate + offset for offset in range(legs)]
        if sys.platform == "win32":
            ports += [port + 1000 for port in ports]
        if all(port_bindable(port) for port in ports):
            return candidate
        candidate += legs
    raise SystemExit(f"no bindable base port found at or above {start}")


def resolve_endpoint(port: int) -> str | int:
    """The leg server's JSON-RPC endpoint (platform-shaped)."""
    from corpus_kb.socket_target import resolve_socket_target

    return resolve_socket_target({"server": {"port": port}})


def read_server_token(config_path: Path, home_dir: Path) -> str | None:
    """The server's token, from the leg's redirected data home."""
    import corpus_kb.socket_identity as socket_identity

    socket_identity._DATA_HOME = home_dir / ".corpus-kb"
    return socket_identity.read_token({"server": {"port": _port_of(config_path)}})


def _port_of(config_path: Path) -> int:
    import yaml

    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    server = data.get("server") if isinstance(data, dict) else {}
    port = server.get("port") if isinstance(server, dict) else 0
    return int(port) if port else 0


def read_identity(
    config_path: Path, home_dir: Path, timeout_s: float = 2.0
) -> dict[str, object] | None:
    """One reserved server_info call; None while the server is silent."""
    from corpus_kb.socket_client import RouteTarget, send_request
    from corpus_kb.socket_identity import IDENTITY_METHOD

    port = _port_of(config_path)
    token = read_server_token(config_path, home_dir) or ""
    target = RouteTarget(endpoint=resolve_endpoint(port), token=token)
    try:
        return asyncio.run(
            send_request(
                target, IDENTITY_METHOD, {}, timeout_s=timeout_s, token=token
            )
        )
    except Exception:
        return None


def wait_for_first_answer(
    config_path: Path, home_dir: Path, timeout_s: float = 180.0
) -> tuple[float, dict[str, object]]:
    """Seconds until the server answers server_info, then the answer."""
    start = time.monotonic()
    deadline = start + timeout_s
    while time.monotonic() < deadline:
        answer = read_identity(config_path, home_dir, timeout_s=2.0)
        if answer is not None:
            return time.monotonic() - start, answer
        time.sleep(0.25)
    raise SystemExit("leg server never answered the identity request")


def _spawn_with_logs(
    cmd: list[str], env: dict[str, str], cwd: Path
) -> subprocess.Popen[bytes]:
    """Popen without pipes; server output goes to the leg log files."""
    import subprocess

    logs = cwd / "logs"
    return subprocess.Popen(  # noqa: S603 — fixed argv, no shell
        cmd, cwd=str(cwd), env=env,
        stdout=open(logs / "server-out.log", "ab"),
        stderr=open(logs / "server-err.log", "ab"),
    )


def start_server(
    venv_dir: Path,
    config_path: Path,
    env: dict[str, str],
    work_dir: Path,
    port: int,
) -> tuple[subprocess.Popen[bytes], StageRun]:
    """Spawn `corpus-kb start` without waiting; (proc, run stub).

    The port is explicit: --port's default (8010) overrides the config
    file, so config and server must name the same port.
    """
    cmd = [
        str(venv_corpus_kb(venv_dir)),
        "start",
        "--transport",
        "http",
        "--port",
        str(port),
    ]
    proc = _spawn_with_logs(cmd, env=env, cwd=work_dir)
    stub = StageRun("start", 0.0, 0, "", "", proc.pid)
    return proc, stub


def stop_server(proc: subprocess.Popen[bytes]) -> None:
    """Kill the server tree (a dead Windows launcher leaves a python
    child holding the venv)."""
    from footprint_lib import kill_tree

    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:
            pass
    kill_tree(proc.pid)


__all__ = [
    "DEFAULT_EMBED_DIMS",
    "DEFAULT_EMBED_MODEL",
    "child_env",
    "pick_base_port",
    "port_bindable",
    "read_identity",
    "resolve_endpoint",
    "start_server",
    "stop_server",
    "venv_corpus_kb",
    "venv_python",
    "wait_for_first_answer",
    "write_leg_config",
]
