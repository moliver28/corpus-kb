"""Plugin userConfig, the study environment, and the overlay (issue #351).

Claude Code prompts for ``userConfig`` keys when the plugin is enabled and
exports each one as ``CLAUDE_PLUGIN_OPTION_<KEY>``. This module reads them,
builds the per-study environment for engine runs, and resolves the config
overlay file. The plugin never parses YAML: it only passes the overlay path
through ``CORPUS_KB_CONFIG_OVERLAY``.

Stdlib only.
"""

from __future__ import annotations

import os
from pathlib import Path

from engine_paths import plugin_data_dir, state_dir

BASE_PORT_DEFAULT = 8010
DEFAULT_BACKEND_DEFAULT = "duckdb"
MASTER_DATABASE_DEFAULT = "corpus_kb_master"
MASTER_SLUG = "master"

OVERLAY_FILENAME = "config.overlay.yaml"
LEGACY_OVERLAY_FILENAME = "config.overrides.yaml"


def option(key: str) -> str:
    """One userConfig value from the environment; empty when unset."""
    return os.environ.get(f"CLAUDE_PLUGIN_OPTION_{key.upper()}", "").strip()


def base_port() -> int:
    """The first port a study server may take."""
    raw = option("base_port")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return BASE_PORT_DEFAULT


def master_database() -> str:
    """The one database name that holds every project."""
    return option("master_database") or MASTER_DATABASE_DEFAULT


def default_backend() -> str:
    """The storage backend. DuckDB is the only backend the plugin supports."""
    return DEFAULT_BACKEND_DEFAULT


def socket_path(slug: str = MASTER_SLUG) -> Path:
    """The one socket file of the master server. The slug is ignored."""
    return plugin_data_dir() / "sockets" / f"{MASTER_SLUG}.sock"


def overlay_path() -> Path | None:
    """The overlay file to pass through, or ``None``.

    The owner's legacy ``<state>/config.overrides.yaml`` wins when it
    exists, so their file keeps working. Otherwise the plugin overlay at
    ``<plugin data>/config.overlay.yaml`` is used when present. Neither is
    ever parsed here.
    """
    legacy = state_dir() / LEGACY_OVERLAY_FILENAME
    if legacy.is_file():
        return legacy
    ours = plugin_data_dir() / OVERLAY_FILENAME
    if ours.is_file():
        return ours
    return None


def study_env(slug: str, study: dict[str, object]) -> dict[str, str]:
    """The environment for one study's engine run (server, CLI, doctor).

    Sets the study database URL and backend, one socket path, and the
    overlay when one exists. The overlay passes through untouched.
    """
    env = dict(os.environ)
    env["CORPUS_KB_DATABASE_URL"] = str(study.get("database_url", ""))
    env["CORPUS_KB_DATABASE_BACKEND"] = str(study.get("backend", "duckdb"))
    env["CORPUS_KB_SOCKET_PATH"] = str(socket_path(slug))
    overlay = overlay_path()
    if overlay is not None:
        env["CORPUS_KB_CONFIG_OVERLAY"] = str(overlay)
    return env
