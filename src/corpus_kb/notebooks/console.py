"""The marimo ASGI mount (UX program Wave 6, lazy mount design F5c).

The ONLY module that imports marimo. Lazy-dependency contract (the
``ui/app.py`` pattern, from ``topics/engine.py``): stdlib-only module
imports, one import seam, and a typed ``MarimoDependencyError`` whose
remediation names the ``[notebook]`` extra. CI never installs the
extra; tests drive the seam with a ModuleNotFoundError and never
import marimo.

Design F5(c): the ~1 s marimo import no longer runs at server start.
Start does the cheap checks (directory, extra presence) and mounts a
lazy ASGI app; the marimo import and the ASGI build run on the FIRST
``/notebooks`` request (measured: ``import marimo`` ~980 ms on the
reference laptop). A build failure answers 503 with one honest log
line — a broken console must not kill the server.

Known wart, documented on purpose: notebooks reload on server restart.
The console serves the configured directory dynamically, but a running
marimo server caches notebook modules until the process restarts.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import threading
from pathlib import Path
from types import ModuleType
from typing import Protocol, cast

from corpus_kb.errors import DependencyMissingError

logger = logging.getLogger(__name__)

NOTEBOOK_EXTRA_REMEDIATION = "pip install 'corpus-kb[notebook]'"

# The mount point on the running HTTP app (one server, one port).
NOTEBOOKS_MOUNT_PATH = "/notebooks"


class MountableApp(Protocol):
    """The one ASGI-app surface the console needs (FastAPI or a test double)."""

    def mount(self, path: str, app: object) -> object: ...


class AsgiApp(Protocol):
    """The ASGI callable the built marimo app satisfies."""

    async def __call__(self, scope: object, receive: object, send: object) -> None: ...


class AsgiSend(Protocol):
    """The ASGI ``send`` awaitable (one message dict per call)."""

    async def __call__(self, message: object) -> None: ...


class MarimoDependencyError(DependencyMissingError):
    """The ``[notebook]`` extra is not installed."""

    remediation = NOTEBOOK_EXTRA_REMEDIATION


def _import_module(name: str) -> ModuleType:
    """The one import seam (tests substitute a ModuleNotFoundError here)."""
    return importlib.import_module(name)


def _find_spec(name: str) -> object | None:
    """The presence seam (tests substitute None here); never imports."""
    return importlib.util.find_spec(name)


def load_marimo() -> ModuleType:
    """Import marimo lazily; a missing extra is a typed error."""
    try:
        return _import_module("marimo")
    except ModuleNotFoundError as exc:
        raise MarimoDependencyError(
            "The notebooks console needs the marimo package (the [notebook] extra)."
        ) from exc


def mount_notebooks(app: object, directory: str | Path) -> bool:
    """Register the notebooks console at ``/notebooks``. NEVER raises.

    Returns True when the console will serve (the marimo import itself
    runs on first use, design F5c). A missing ``[notebook]`` extra or an
    absent directory logs ONE honest line and returns False.
    """
    path = Path(directory)
    if not path.is_dir():
        logger.warning(
            "Notebooks directory %s not found — notebooks console disabled. "
            "Point notebooks.directory at a folder of marimo .py notebooks.",
            path,
        )
        return False
    if _find_spec("marimo") is None:
        logger.info(
            "[notebook] extra not installed — notebooks console disabled. %s",
            NOTEBOOK_EXTRA_REMEDIATION,
        )
        return False
    try:
        cast("MountableApp", app).mount(NOTEBOOKS_MOUNT_PATH, _LazyMarimoApp(path))
    except Exception as exc:
        logger.warning("Notebooks console failed to mount (%s); continuing without it.", exc)
        return False
    logger.info(
        "Notebooks console mounts at %s on first use (directory: %s).",
        NOTEBOOKS_MOUNT_PATH,
        path,
    )
    return True


class _LazyMarimoApp:
    """Builds the marimo ASGI app on the first request; serves 503 on failure."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._app: AsgiApp | None = None
        self._lock = threading.Lock()

    async def __call__(self, scope: object, receive: object, send: AsgiSend) -> None:
        app = self._app
        if app is None:
            with self._lock:
                app = self._app
                if app is None:
                    try:
                        app = cast(
                            "AsgiApp",
                            _build_asgi_app(load_marimo(), self._directory),
                        )
                    except Exception as exc:
                        logger.warning("Notebooks console failed to load (%s).", exc)
                        await _send_unavailable(send)
                        return
                    self._app = app
        await app(scope, receive, send)


async def _send_unavailable(send: AsgiSend) -> None:
    """One typed 503 body for a console that could not build."""
    body = b'{"detail": "notebooks console failed to load; check the server log"}'
    await send(
        {
            "type": "http.response.start",
            "status": 503,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _build_asgi_app(marimo: ModuleType, directory: Path) -> object:
    """The dynamic-directory ASGI app (one marimo server, many notebooks).

    marimo's attributes resolve through ModuleType (the package is an
    optional extra with no import-time presence), so the builder chain
    is untyped by necessity; the calls mirror marimo's documented API.
    """
    builder = marimo.create_asgi_app()
    # marimo >= 0.25 takes a keyword-only mount path. Passing the outer mount
    # path keeps the dynamic middleware's base_path in sync with the FastAPI
    # app.mount(NOTEBOOKS_MOUNT_PATH, ...) below (same URL layout as the old
    # positional-directory API; marimo handles both stripped and kept prefixes).
    return builder.with_dynamic_directory(
        path=NOTEBOOKS_MOUNT_PATH, directory=str(directory)
    ).build()
