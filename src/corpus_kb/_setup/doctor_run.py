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

import json
import os
from typing import Any


async def doctor_cmd(config: dict[str, Any], json_output: bool = False) -> int:
    """Read-only diagnostic command.

    Issue #348 exit rule: 3 when the configured database is unreachable
    (the same meaning exit 3 has for ``ask``), 0 when the database answered
    — even when warnings fired. ``--json`` prints one machine-readable report.
    """
    from corpus_kb._setup.doctor_engine import resolved_backend
    from corpus_kb._setup.doctor_report import doctor_json_report, print_doctor_report
    from corpus_kb._setup.install import (
        DEFAULT_OLLAMA_URL,
        check_extensions,
        check_ollama,
        check_postgres,
        detect_profile,
        load_installer_profiles,
    )

    info = detect_profile()
    profiles = load_installer_profiles(config)
    profile = profiles.get(info["profile"], {})
    info["recommended_model"] = profile.get("model", "nomic-embed-text")

    from corpus_kb.config import config_file_path, config_overlay_paths

    config_file = config_file_path()
    info["config_file"] = str(config_file) if config_file else "packaged default"
    info["overlay_paths"] = [str(overlay) for overlay in config_overlay_paths()]

    # Offline config-truth checks (no Postgres needed).
    from corpus_kb._setup.doctor_config_keys import config_key_check, postgres_extra_check
    from corpus_kb._setup.doctor_env import env_var_check

    env_check = [env_var_check(), config_key_check(), postgres_extra_check(config)]

    db_cfg = config.get("database", {})
    # Runtime precedence (review F-1): env wins over config so doctor probes
    # the SAME deployment research commands do. install_cmd/setup_cmd keeps
    # config-first (the installer targets the docker stack).
    conn_str = os.environ.get("CORPUS_KB_DATABASE_URL", "") or str(
        db_cfg.get("connection_string", "")
    )
    backend = resolved_backend(config)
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

    emb_cfg = config.get("embedding", {})
    ollama_url = str(emb_cfg.get("base_url", DEFAULT_OLLAMA_URL))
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
    # reads ``reachable``. The machine --json report gains no key (F-4).
    from corpus_kb._setup.doctor_capabilities import capability_lists

    capability_lists = await capability_lists(config, conn_str, bool(info["ollama_ok"]))

    if json_output:
        report = doctor_json_report(
            info, env_check, research, storage, config, conn_str, journey, master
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
    return 0 if reachable else 3
