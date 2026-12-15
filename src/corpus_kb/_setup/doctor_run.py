"""The ``doctor`` command body (zero-drift split of ``install.py``).

``install.py`` sits at its size ceiling, so the command body moves here
and ``install`` re-exports the name — every ``install.doctor_cmd``
import and test seam keeps working. The collaborators tests patch
(``install.check_extensions``, ``install.check_ollama``) resolve
through the install module at CALL time, so the seams are unchanged.
The capability section (moving-parts F1) rides this module: the lists
are informational and the machine ``--json`` report gains no key
(cross-program K2/F-4).
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Awaitable
from typing import Any, Protocol, cast


class _InstallModule(Protocol):
    """The install-module members the doctor resolves at call time.

    The Protocol exists so the dynamic resolver keeps a real type: the
    seams stay patchable on ``install.*`` and the import graph stays
    free of a static ``doctor_run -> install`` edge.
    """

    DEFAULT_OLLAMA_URL: str

    def check_extensions(
        self, connection_string: str
    ) -> Awaitable[dict[str, tuple[bool, str]] | None]:
        """Probe the Postgres extensions migrations 004/005 need."""
        ...

    def check_ollama(self, base_url: str) -> Awaitable[tuple[bool, str]]:
        """Probe the Ollama tags endpoint."""
        ...

    def check_postgres(self, connection_string: str) -> Awaitable[tuple[bool, str]]:
        """Probe the Postgres DSN with a bounded wait."""
        ...

    def detect_profile(self) -> dict[str, Any]:
        """Detect the machine profile (OS, Python, RAM, VRAM)."""
        ...

    def load_installer_profiles(self, config: dict[str, Any]) -> dict[str, Any]:
        """Load the installer profile table for one config."""
        ...


def doctor_conn_str(config: dict[str, Any]) -> str:
    """The runtime DSN the doctor probes (review F-1, then #701).

    Env wins over config (the F-1 order the f3 gate pins), then the
    scheme rule every surface opens the store with applies: a bare
    DuckDB file path under ``database.backend: duckdb`` accepts the
    ``duckdb:///`` prefix the engine adds, so the doctor probes the
    file instead of failing the pair the engine accepts.
    """
    from corpus_kb.storage.connect import DUCKDB_DSN_PREFIX, is_duckdb_dsn

    db_raw = config.get("database")
    db = db_raw if isinstance(db_raw, dict) else {}
    raw = os.environ.get("CORPUS_KB_DATABASE_URL", "") or str(db.get("connection_string") or "")
    backend = os.environ.get("CORPUS_KB_DATABASE_BACKEND", "") or str(db.get("backend") or "")
    if backend == "duckdb" and raw and not is_duckdb_dsn(raw) and "://" not in raw:
        return DUCKDB_DSN_PREFIX + raw.replace("\\", "/")
    return raw


def doctor_ollama_url(config: dict[str, Any]) -> str:
    """The Ollama URL the doctor probes: the configured base_url (#701).

    ``load_config`` merged ``CORPUS_KB_OLLAMA_HOST`` into
    ``embedding.base_url`` in production, so a deployment with a server
    at a configured URL is probed there. An empty or missing value
    falls back to the shipped default (resolved through the same
    importlib install seam as the doctor's probes: the import graph
    gains no static ``doctor_run -> install`` edge).
    """
    install = cast(_InstallModule, importlib.import_module("corpus_kb._setup.install"))
    emb_cfg = config.get("embedding")
    configured = emb_cfg.get("base_url") if isinstance(emb_cfg, dict) else None
    if isinstance(configured, str) and configured:
        return configured
    return str(install.DEFAULT_OLLAMA_URL)


def _raw_file_config(config_file: Any) -> dict[str, Any] | None:
    """The RAW user file config, or None without a readable file."""
    if config_file is not None and config_file.is_file():
        import yaml

        loaded = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    return None


async def doctor_cmd(config: dict[str, Any], json_output: bool = False) -> int:
    """Read-only diagnostic command.

    Issue #348 exit rule: 3 when the configured database is unreachable
    (the same meaning exit 3 has for ``ask``), 0 when the database answered
    — even when warnings fired. ``--json`` prints one machine-readable report.
    """
    from corpus_kb._setup.doctor_engine import resolved_backend

    # The collaborators resolve through the install module at CALL time
    # (importlib, the setup_common seam pattern): the test seams stay on
    # install.* and the static import graph gains no install edge here
    # (tests/test_setup_import_cycles.py pins the cycle-free graph).
    install = cast(_InstallModule, importlib.import_module("corpus_kb._setup.install"))
    check_extensions = install.check_extensions
    check_ollama = install.check_ollama
    check_postgres = install.check_postgres
    detect_profile = install.detect_profile
    load_installer_profiles = install.load_installer_profiles

    info = detect_profile()
    profiles = load_installer_profiles(config)
    profile = profiles.get(info["profile"], {})
    info["recommended_model"] = profile.get("model", "nomic-embed-text")

    from corpus_kb.config import config_file_path, config_overlay_paths

    config_file = config_file_path()
    info["config_file"] = str(config_file) if config_file else "packaged default"
    info["overlay_paths"] = [str(overlay) for overlay in config_overlay_paths()]

    # Offline config-truth checks (no Postgres needed); the gate check
    # names a config file the engine refuses (GAP-01 row 6).
    from corpus_kb._setup.doctor_config_keys import (
        config_gate_check,
        config_key_check,
        postgres_extra_check,
    )
    from corpus_kb._setup.doctor_env import env_var_check

    backend = resolved_backend(config)
    file_config = _raw_file_config(config_file)
    env_check = [
        env_var_check(),
        config_key_check(),
        config_gate_check(config, file_config, backend),
        postgres_extra_check(config),
    ]

    # The runtime DSN (review F-1, then #701): the same resolution the
    # storage surfaces use, so a bare DuckDB file path probes instead
    # of failing.
    conn_str = doctor_conn_str(config)
    info["backend"] = backend
    if backend == "duckdb":
        # The deployment does not run Postgres: report that honestly and
        # probe the DuckDB file through the storage checks below instead.
        info["postgres_ok"], info["postgres_msg"] = False, "not used (database.backend: duckdb)"
    else:
        info["postgres_ok"], info["postgres_msg"] = (
            await check_postgres(conn_str) if conn_str else (False, "no connection string")
        )
    info["extensions"] = await check_extensions(conn_str) if info["postgres_ok"] else None

    ollama_url = doctor_ollama_url(config)
    info["ollama_ok"], info["ollama_msg"] = await check_ollama(ollama_url)

    # Research checks: read-only, guarded on postgres_ok; never flips exit.
    research = None
    if info["postgres_ok"]:
        from corpus_kb._setup.doctor_research import research_checks

        research = await research_checks(
            conn_str, config, info.get("extensions"), ollama_ok=info["ollama_ok"]
        )

    # Storage-portability (program §9): engine line + DuckDB health checks.
    # Novice journey (W3): the same probe the SPA composes, so CLI and UI
    # cannot disagree. Both read-only; neither flips the exit code.
    from corpus_kb._setup.doctor_engine import database_reachable
    from corpus_kb._setup.doctor_journey import journey_checks
    from corpus_kb._setup.doctor_master import master_section
    from corpus_kb._setup.doctor_storage import storage_checks

    storage = await storage_checks(config, conn_str, bool(info["postgres_ok"]))
    reachable = database_reachable(backend, bool(info["postgres_ok"]), storage)
    journey = await journey_checks(config, conn_str, reachable, bool(info["ollama_ok"]))
    master = await master_section(config, conn_str)

    # Capability table (F1): informational lists; the exit code only
    # reads ``reachable``. The W4 runtime block rides the machine --json
    # report's ``capability`` key; the text lists stay the same lines.
    from corpus_kb._setup.doctor_capabilities import capability_lists
    from corpus_kb.registry.capabilities.capability_block import capability_block

    capability_lists = await capability_lists(config, conn_str, bool(info["ollama_ok"]))
    runtime_block = await capability_block(
        config, conn_str=conn_str, ollama_ok=bool(info["ollama_ok"])
    )

    _emit_report(
        json_output,
        info,
        env_check,
        research,
        storage,
        config,
        conn_str,
        journey,
        master,
        capability_lists,
        runtime_block,
    )
    return 0 if reachable else 3


def _emit_report(
    json_output: bool,
    info: dict[str, Any],
    env_check: Any | None,
    research: list[Any] | None,
    storage: list[Any] | None,
    config: dict[str, Any],
    conn_str: str,
    journey: list[Any] | None,
    master: list[Any] | None,
    capability_lists: object,
    capability: dict[str, Any] | None,
) -> None:
    """Print the text report or the machine one (the doctor's tail)."""
    from corpus_kb._setup.doctor_report import doctor_json_report, print_doctor_report

    if json_output:
        report = doctor_json_report(
            info, env_check, research, storage, config, conn_str, journey, master, capability
        )
        print(json.dumps(report, indent=2))
    else:
        print_doctor_report(
            info,
            research,
            env_check=env_check,
            storage=storage,
            journey=journey,
            master=master,
            capabilities=capability_lists,
        )
