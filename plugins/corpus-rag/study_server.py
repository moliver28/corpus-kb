"""Master server manager (issue #351).

One ``corpus-kb start`` serves every project: HTTP on the master port, with
the master database URL and backend, the master socket path, and the config
overlay in the environment. The process detaches and logs to
``<data>/logs/master.log``. The master row in the registry holds its port
and pid. A project row never holds either.

Health probe: ``GET /api/doctor`` then ``GET /api/stats``, once a second,
up to 90 seconds. If the process exits first, the error prints the log
path and its last lines.

DuckDB allows one writer per file, so migrate, reembed, doctor, and
backup stop the master server first and wait up to 30 seconds.

Stdlib only. ``subprocess`` and HTTP seams are module functions that
tests replace.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import op_client
import study_config
import study_registry
from engine_paths import plugin_data_dir
from process_utils import as_pid, pid_alive, terminate_pid
from study_config import study_env

START_TIMEOUT_DEFAULT = 90.0
STOP_GRACE_DEFAULT = 30.0
PROBE_PATHS = ("/api/doctor", "/api/stats")

#: The POSIX venv script execs, so the spawned pid IS the server; only
#: Windows splits it (the pip ``corpus-kb.exe`` shim stays resident and
#: spawns the python child, #638 F5).
_IS_NT = os.name == "nt"


class ServerError(Exception):
    """A user-facing server failure."""


def logs_dir() -> Path:
    return plugin_data_dir() / "logs"


def base_url(study: dict) -> str:
    return f"http://127.0.0.1:{int(study.get('port') or 0)}"


def probe(port: int, timeout: float = 5.0) -> bool:
    """True when the master server answers /api/doctor or /api/stats."""
    for path in PROBE_PATHS:
        try:
            op_client.get_json(f"http://127.0.0.1:{port}{path}", timeout=timeout)
        except op_client.HttpError:
            continue
        return True
    return False


def wait_healthy(
    port: int,
    pid: int | None,
    timeout: float,
    sleep=time.sleep,
    probe_fn=None,
    alive_fn=None,
) -> bool:
    """Probe once a second until healthy or the timeout passes.

    Returns False early when the process exits before health arrives.
    """
    check = probe_fn if probe_fn is not None else probe
    alive = alive_fn if alive_fn is not None else pid_alive
    deadline = time.monotonic() + timeout
    while True:
        if check(port):
            return True
        if pid is not None and not alive(pid):
            return False
        if time.monotonic() >= deadline:
            return False
        sleep(1.0)


def _log_tail(log_path: Path, lines: int = 10) -> str:
    try:
        content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])


def _windows_listener_pid(port: int) -> int | None:
    """The pid listening on ``port`` on Windows, or None.

    The pip ``corpus-kb.exe`` shim stays resident and spawns the real
    python server as a child, so ``Popen.pid`` names the shim while the
    child binds the port and holds the DuckDB file lock (#638 F5). The
    registry and the lock note need the holder, so ``netstat -ano``
    names the listening pid; None falls back to the spawned pid.
    """
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return _parse_netstat_listener(out, port)


def _parse_netstat_listener(text: str, port: int) -> int | None:
    """The first LISTENING pid for ``port`` in ``netstat -ano`` text."""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3] == "LISTENING" and parts[1].endswith(f":{port}"):
            return int(parts[4])
    return None


def start(cli: str, slug: str, study: dict, wait: float | None = None) -> int:
    """Start the master server detached; return its pid.

    The slug names the project that asked. The log file is ``master.log``.

    On Windows the pid names the real server, not the pip shim: the
    shim stays resident and spawns the python child that binds the
    port and holds the DuckDB lock (#638 F5), so the recorded pid must
    be the listener or the lock-note match and ``stop`` both miss.

    Raises ``ServerError`` with the log path and last lines when the
    process exits first or never turns healthy.
    """
    port = int(study.get("port") or 0)
    log_path = logs_dir() / f"{study_config.MASTER_SLUG}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    study_config.socket_path().parent.mkdir(parents=True, exist_ok=True)
    env = study_env(slug, study)
    command = [cli, "start", "--transport", "http", "--port", str(port), "--no-ui"]
    popen_kwargs: dict[str, object] = {"start_new_session": os.name != "nt"}
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    with log_path.open("ab") as log:
        process = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=env,
            close_fds=True,
            **popen_kwargs,
        )
    pid = process.pid
    timeout = START_TIMEOUT_DEFAULT if wait is None else wait
    if wait_healthy(port, pid, timeout):
        if _IS_NT:
            return _windows_listener_pid(port) or pid
        return pid
    tail = _log_tail(log_path)
    if not pid_alive(pid):
        # Issue #638: name a port collision in plain words, so a crash
        # caused by another study's server (or any process) reads as
        # "port busy" instead of a mystery abort.
        busy = ""
        if not study_registry.port_free(port):
            busy = f" The port {port} is busy. Another process holds it."
        raise ServerError(
            f"The master server exited during start (project '{slug}').{busy} "
            f"Log: {log_path}\n{tail}"
        )
    terminate_pid(pid, grace=5.0)
    raise ServerError(
        f"The master server did not turn healthy in {timeout:g}s (project '{slug}'). "
        f"Log: {log_path}\n{tail}"
    )


def stop_study(slug: str, study: dict, grace: float = STOP_GRACE_DEFAULT) -> bool:
    """Stop the master server; clear the pid in the row. True when stopped."""
    pid = as_pid(study.get("pid"))
    if pid is None or not pid_alive(pid):
        study["pid"] = None
        return False
    terminate_pid(pid, grace=grace)
    study["pid"] = None
    return True


def ensure_running(cli: str, registry: dict, slug: str, study: dict) -> dict:
    """The master server up; persist pid or port changes. Returns the row."""
    port = int(study.get("port") or 0)
    pid = as_pid(study.get("pid"))
    if pid is not None and pid_alive(pid):
        if probe(port):
            return study
        if wait_healthy(port, pid, 10.0):
            return study
        stop_study(slug, study)
        pid = None
    if not port:
        study["port"] = study_registry.allocate_port(registry)
    elif pid is None and not study_registry.port_free(port):
        # A foreign process holds the port; move the master to a free one.
        study["port"] = study_registry.allocate_port(registry)
    study["pid"] = start(cli, slug, study)
    study_registry.save_registry(registry)
    return study


def stop_before(slug: str, study: dict, reason: str, grace: float = STOP_GRACE_DEFAULT) -> bool:
    """DuckDB allows one writer per file: stop the master server first.

    Only DuckDB studies run a server that holds the file. Others return False. The
    caller persists the cleared pid when it saves the registry.
    """
    if str(study.get("backend", "")) != "duckdb":
        return False
    if stop_study(slug, study, grace=grace):
        print(f"Stopped the master server first ({reason}); DuckDB allows one writer.")
        return True
    return False
