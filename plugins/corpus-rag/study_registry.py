"""The study registry: many project slugs, one master database, one port.

File: ``<plugin data>/studies.json``. Keys: ``active``, ``master``
(``{database_url, port, backend, pid}``) and ``studies`` (``{slug:
{paradigm?}}``). A study is a project in the master database. Writes hold
a lock file and land with an atomic rename (see ``registry_io``). On
first run a 0.6.0 ``<state>/projects.json`` (``projects{slug: {db, port,
pid, backend}}``) imports into the new file; the old file stays.

Study selection, first match wins (issue #351):

1. ``-p <slug>`` when given.
2. The slug in the folder's ``.claude/corpus.json``, searched upward.
3. The registry ``active`` study.
4. Nothing: raise and tell the user to name one.

Slug rule: lowercase; non-alphanumerics become ``_``; repeats collapse;
edge ``_`` strips. Database name ``corpus_kb_master`` (userConfig
``master_database``). DuckDB file ``<data>/duckdb/corpus_kb_master.duckdb``.
A project id is ``uuid5(NAMESPACE_URL, "<tenant id>:<slug>")``, the engine rule.

Stdlib only.
"""

from __future__ import annotations

import contextlib
import json
import re
import socket
import threading
import uuid
from collections.abc import Callable
from pathlib import Path

import registry_io
import study_config
from engine_paths import plugin_data_dir, state_dir
from study_config import base_port

REGISTRY_FILENAME = "studies.json"
LEGACY_FILENAME = "projects.json"
LOCK_SUFFIX = ".lock"
TMP_SUFFIX = ".tmp"
PORT_SEARCH_LIMIT = 200
DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000001"
MASTER_KEYS = ("database_url", "port", "backend", "pid")
NO_STUDY_MESSAGE = "Name a study with -p, or run `corpus-rag use <slug>`."

_process_lock = threading.Lock()


class RegistryError(Exception):
    """A user-facing registry failure."""


def data_dir() -> Path:
    """The plugin data folder that holds the registry."""
    return plugin_data_dir()


def registry_path() -> Path:
    return data_dir() / REGISTRY_FILENAME


def legacy_path() -> Path:
    """The 0.6.0 ``projects.json`` that imports on first run."""
    return state_dir() / LEGACY_FILENAME


def empty_registry() -> dict:
    return {"active": None, "master": None, "studies": {}}


def slugify(raw: str) -> str:
    """Lowercase; non-alphanumerics become ``_``; repeats collapse; edges strip."""
    slug = re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", raw.lower())).strip("_")
    if not slug:
        raise RegistryError(f"'{raw}' makes an empty study slug. Use letters and numbers.")
    return slug


def database_name(slug: str | None = None) -> str:
    """The master database name. The slug argument is ignored."""
    return study_config.master_database()


def duckdb_file(slug: str | None = None) -> Path:
    """The master DuckDB file. The slug argument is ignored.

    The registered master URL wins, so a master kept outside the plugin
    folder (for example ``~/.corpus-kb/duckdb``) is found. The plugin data
    folder is the fallback for a new master.
    """
    try:
        master = load_registry().get("master")
    except Exception:  # noqa: BLE001 - a broken registry must not hide the default
        master = None
    url = str(master.get("database_url") or "") if isinstance(master, dict) else ""
    prefix = "duckdb:///"
    if url.startswith(prefix) and Path(url[len(prefix):]).is_absolute():
        return Path(url[len(prefix):])
    return data_dir() / "duckdb" / f"{database_name()}.duckdb"


def project_id_for(slug: str, tenant_id: str = DEFAULT_TENANT_ID) -> str:
    """The engine rule for a project id (``tools/project_tools.py``)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}:{slug}"))


def _read_registry(path: Path) -> dict:
    """Parse and validate one registry file."""
    try:
        registry = json.loads(registry_io.read_with_retry(path))
    except ValueError as exc:
        raise RegistryError(
            f"The study registry at {path} is not valid JSON. Fix or delete the file."
        ) from exc
    if not isinstance(registry, dict):
        raise RegistryError(f"The study registry at {path} must hold a JSON object.")
    registry.setdefault("active", None)
    registry.setdefault("studies", {})
    registry.setdefault("master", None)
    return registry


def load_registry() -> dict:
    """Read the registry; import a 0.6.0 ``projects.json`` on first run."""
    path = registry_path()
    if not path.is_file():
        imported = _import_legacy()
        if imported is not None:
            save_registry(imported)
            return imported
        return empty_registry()
    return _read_registry(path)


def _import_legacy() -> dict | None:
    """Map 0.6.0 ``projects`` rows to the new ``studies`` shape."""
    legacy = legacy_path()
    if not legacy.is_file():
        return None
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict) or not projects:
        return None
    studies: dict[str, dict] = {}
    for slug, row in projects.items():
        if not isinstance(row, dict):
            continue
        study: dict = {}
        if row.get("paradigm"):
            study["paradigm"] = row["paradigm"]
        studies[str(slug)] = study
    if not studies:
        return None
    registry = empty_registry()
    registry["studies"] = studies
    if isinstance((active := data.get("active")), str) and active in studies:
        registry["active"] = active
    return registry


def save_registry(registry: dict) -> None:
    """Write the registry: lock file, temp file, atomic rename."""
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = Path(str(path) + LOCK_SUFFIX)
    with _process_lock:
        try:
            registry_io.acquire_lock(lock)
            _write_registry(registry)
        except registry_io.LockBusyError as exc:
            raise RegistryError(str(exc)) from exc
        finally:
            registry_io.release_lock(lock)


def _write_registry(registry: dict) -> None:
    """The unlocked write step behind ``save_registry``."""
    tmp = Path(str(registry_path()) + TMP_SUFFIX)
    tmp.write_text(
        json.dumps(registry, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    registry_io.replace_with_retry(tmp, registry_path())


def mutate_registry(mutate: Callable[[dict], object]) -> dict:
    """Load, change, and save the registry under one held lock.

    The lock file spans the read and the write, so two runs cannot lose
    one change (a stale ``pid`` row, for example). A pending 0.6.0
    import lands inside the same span; it never re-locks.
    """
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = Path(str(path) + LOCK_SUFFIX)
    with _process_lock:
        try:
            registry_io.acquire_lock(lock)
            if path.is_file():
                registry = _read_registry(path)
            else:
                imported = _import_legacy()
                registry = imported if imported is not None else empty_registry()
            mutate(registry)
            _write_registry(registry)
            return registry
        except registry_io.LockBusyError as exc:
            raise RegistryError(str(exc)) from exc
        finally:
            registry_io.release_lock(lock)


def port_free(port: int) -> bool:
    """True when no listener holds the port right now.

    No ``SO_REUSEADDR``: on Windows it would let the probe bind a port
    another server already holds, and hand the same port to two studies.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def allocate_port(registry: dict, base: int | None = None) -> int:
    """First free port from the base port upward, skipping the master port."""
    start = base if base is not None else base_port()
    taken = set()
    with contextlib.suppress(TypeError, ValueError):
        taken.add(int((registry.get("master") or {}).get("port") or 0))
    for port in range(start, start + PORT_SEARCH_LIMIT):
        if port in taken:
            continue
        if port_free(port):
            return port
    raise RegistryError(f"No free port from {start} upward in {PORT_SEARCH_LIMIT} tries.")


def folder_study(start: Path | None = None) -> str | None:
    """The study slug in the nearest ``.claude/corpus.json``, or None."""
    current = (start or Path.cwd()).resolve()
    while True:
        marker = current / ".claude" / "corpus.json"
        if marker.is_file():
            return _marker_slug(marker)
        if current.parent == current:
            return None
        current = current.parent


def _marker_slug(marker: Path) -> str | None:
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for key in ("study", "slug"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


class MasterBackedRow(dict):
    """One project's view of the master row.

    A write to ``database_url``, ``port``, ``backend``, or ``pid`` also
    lands in the master row, so a caller that saves the registry keeps it.
    """

    def __init__(self, master: dict, values: dict) -> None:
        super().__init__(values)
        self._master = master

    def __setitem__(self, key, value) -> None:
        super().__setitem__(key, value)
        if key in MASTER_KEYS:
            self._master[key] = value


def master_row(registry: dict, backend: str | None = None) -> dict:
    """The one master row. Build it from userConfig when it is missing.

    ``backend`` sets the storage backend of a new master row only.
    """
    master = registry.get("master")
    if not isinstance(master, dict):
        backend = backend or study_config.default_backend()
        url = f"duckdb:///{duckdb_file()}"
        master = {"database_url": url, "port": None, "backend": backend, "pid": None}
        registry["master"] = master
    return master


def study_view(registry: dict, slug: str) -> MasterBackedRow:
    """A project row that carries the master URL, port, backend, and pid."""
    master = master_row(registry)
    values = dict(registry.get("studies", {}).get(slug, {}))
    values.update({key: master.get(key) for key in MASTER_KEYS})
    values["project_id"] = project_id_for(slug)
    values["slug"] = slug
    return MasterBackedRow(master, values)


def resolve_study(
    registry: dict, explicit: str | None = None, cwd: Path | None = None
) -> tuple[str, dict]:
    """The 4-step selection. Raises ``RegistryError`` with the hint at step 4."""
    studies = registry.get("studies", {})
    if explicit:
        if explicit not in studies:
            raise RegistryError(
                f"No project named '{explicit}'. Run `corpus-rag list`, "
                f"or `corpus-rag provision {explicit}`."
            )
        return explicit, study_view(registry, explicit)
    folder = folder_study(cwd)
    if folder is not None and folder in studies:
        return folder, study_view(registry, folder)
    active = registry.get("active")
    if active and active in studies:
        return active, study_view(registry, active)
    raise RegistryError(NO_STUDY_MESSAGE)


def register_study(
    registry: dict,
    slug: str,
    database_url: str | None = None,
    port: int | None = None,
    backend: str | None = None,
    pid: int | None = None,
    paradigm: str | None = None,
) -> dict:
    """Add one project row and return it.

    A database URL, port, backend, or pid fills the master row when the
    master row has no value for that key yet.
    """
    if not isinstance(registry.get("master"), dict) and database_url:
        registry["master"] = {
            "database_url": database_url,
            "port": int(port) if port else None,
            "backend": backend or study_config.default_backend(),
            "pid": pid,
        }
    master = master_row(registry)
    for key, value in (
        ("database_url", database_url),
        ("port", int(port) if port else None),
        ("backend", backend),
        ("pid", pid),
    ):
        if value is not None and not master.get(key):
            master[key] = value
    study: dict[str, object] = {}
    if paradigm:
        study["paradigm"] = paradigm
    registry.setdefault("studies", {})[slug] = study
    return study


def set_active(registry: dict, slug: str) -> None:
    if slug not in registry.get("studies", {}):
        raise RegistryError(f"No project named '{slug}'. Run `corpus-rag list`.")
    registry["active"] = slug
