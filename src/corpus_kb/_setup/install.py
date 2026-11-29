"""Full-stack intelligent installer for Corpus-KB.

Sub-commands:
  corpus-kb doctor      - read-only system detection and recommendations
  corpus-kb setup       - one-flow guided installer (docker-compose + db + models)
  corpus-kb install     - legacy mutating installation (requires --apply + confirmation)

All mutating actions require explicit user confirmation via input().

Zero-drift split (Wave 3): this module keeps the doctor command, the
setup/install orchestrators, and the argparse entry point. The moved
pieces live in sibling modules and are RE-EXPORTED below so the
historical ``install.<name>`` surface (CLI wiring, tests that patch
``install_module.<name>``) keeps working byte-for-byte:

  install_state.py    checkpoint state (load/save/reset + constants)
  profiles.py         hardware/GPU detection + installer profiles
  setup_steps.py      confirm, service probes, deps/db/model steps, config write
  setup_stack.py      docker stack, image verification, extension/model steps
  doctor_report.py    doctor text report + doctor --json report
  setup_pull_pair.py  stdout router + the concurrent pull pair stages

The setup leaves resolve the patched collaborators through
``setup_common.install_surface``, which loads this module dynamically.
That keeps the module graph acyclic (issue #472). The ``_SetupPlan``
record lives in ``setup_plan.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from typing import Any

import psutil

from corpus_kb._setup.deps_install import install_python_deps
from corpus_kb._setup.doctor_engine import resolved_backend
from corpus_kb._setup.doctor_report import doctor_json_report, print_doctor_report

# NOTE: platform/shutil/subprocess/psutil are imported (not used directly) because the
# installer tests patch them as attributes of THIS module
# (patch.object(install_module.shutil, "which", ...) etc.). Do not remove.
from corpus_kb._setup.install_state import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_CONFIG_PATH,
    INSTALL_PHASES,
    INSTALL_STATE_FILE_NAME,
    INSTALL_STATE_VERSION,
    _install_state_dir,
    _install_state_path,
    load_install_state,
    reset_install_state,
    save_install_state,
)
from corpus_kb._setup.profiles import (
    _detect_gpu_vram_gb,
    load_installer_profiles,
)
from corpus_kb._setup.setup_plan import _SetupPlan, setup_print_dry_run_steps
from corpus_kb._setup.setup_pull_pair import _run_pull_pair, _verify_image_before_pulls
from corpus_kb._setup.setup_pulls import (
    collect_model_consents,
    install_ollama_model,
    setup_compose_pull,
    setup_pull_models,
)
from corpus_kb._setup.setup_stack import (
    DEFAULT_POSTGRES_IMAGE,
    REPO_ROOT,
    _find_compose_command,
    _run_cmd,
    _verify_postgres_image,
    setup_pull_weights,
    setup_start_compose,
    setup_verify_extensions,
)
from corpus_kb._setup.setup_steps import (
    EXTENSION_REMEDIATION,
    EXTENSIONS,
    SETUP_REQUIRED_MODELS,
    check_extensions,
    check_ollama,
    check_postgres,
    confirm,
    install_database,
    install_extension_packages,
    print_next_steps,
    setup_update_config,
    write_config,
)

DEFAULT_OLLAMA_URL = "http://localhost:11434"


def detect_profile() -> dict[str, Any]:
    """Detect hardware profile (patch seam: passes this module's GPU probe)."""
    from corpus_kb._setup.profiles import detect_profile as _detect_profile

    return _detect_profile(_detect_gpu_vram_gb)


async def doctor_cmd(config: dict[str, Any], json_output: bool = False) -> int:
    """Read-only diagnostic command.

    Issue #348 exit rule: 3 when the configured database is unreachable
    (the same meaning exit 3 has for ``ask``), 0 when the database answered
    — even when warnings fired. ``--json`` prints one machine-readable report.
    """
    info = detect_profile()
    profiles = load_installer_profiles(config)
    profile = profiles.get(info["profile"], {})
    info["recommended_model"] = profile.get("model", "nomic-embed-text")

    from corpus_kb.config import config_file_path, config_overlay_paths

    config_file = config_file_path()
    info["config_file"] = str(config_file) if config_file else "packaged default"
    info["overlay_paths"] = [str(overlay) for overlay in config_overlay_paths()]

    # Offline config-truth checks (no Postgres needed).
    from corpus_kb._setup.doctor_config_keys import config_key_check
    from corpus_kb._setup.doctor_env import env_var_check

    env_check = [env_var_check(), config_key_check()]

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

    if json_output:
        report = doctor_json_report(
            info, env_check, research, storage, config, conn_str, journey, master
        )
        print(json.dumps(report, indent=2))
    else:
        print_doctor_report(
            info, research, env_check=env_check, storage=storage, journey=journey, master=master
        )
    return 0 if reachable else 3


async def install_cmd(config: dict[str, Any], apply: bool, force: bool) -> int:
    """Mutating installation command."""
    info = detect_profile()
    profiles = load_installer_profiles(config)
    profile_cfg = profiles.get(info["profile"], {})
    model = profile_cfg.get("model", "nomic-embed-text")

    conn_str = str(config.get("database", {}).get("connection_string", "")) or os.environ.get(
        "CORPUS_KB_DATABASE_URL", ""
    )

    print("\n=== Corpus-KB Installer ===")
    print(f"Detected profile: {info['profile']}")
    print(f"Recommended model: {model}")
    if not apply:
        print("\nThis was a dry run. Re-run with --apply to make changes.")
        print("========================\n")
        return 0

    print("\nWARNING: --apply will modify this machine's Python packages,")
    print("database, and Ollama models. Each step requires confirmation.\n")

    exit_code = 0
    exit_code |= install_python_deps()
    if conn_str:
        exit_code |= await install_database(conn_str, apply)
    else:
        print("\n[Step 2/5] No database connection string; skipping database setup.")
    exit_code |= install_ollama_model(model, apply)
    exit_code |= write_config(info["profile"], config, force)
    print_next_steps()
    return exit_code


async def _phase_compose(
    state: dict[str, Any],
    config: dict[str, Any],
    completed: list[str],
    *,
    compose_cmd: str | None,
    build_local: bool,
) -> int:
    """Phase: docker compose stack start (checkpointed).

    The image-signature check moved ahead of the concurrent pull pair
    (`_verify_image_before_pulls`), so setup never downloads an image it
    would refuse to start. A compose START failure is not fatal — the
    later phases still run, matching the historical behavior.
    """
    if "compose" in completed:
        print("\n[Step 1/6] Docker compose stack already started; skipping.")
        return 0
    if not compose_cmd:
        print("\n[Step 1/6] docker / docker-compose not found; skipping stack start.")
        print("  Install Docker, then re-run setup.")
        print("  Or run: corpus-kb setup --backend duckdb for a no-Docker setup.")
        return 0
    exit_code = setup_start_compose(compose_cmd, apply=True, build_local=build_local)
    if not exit_code:
        completed.append("compose")
        save_install_state(state, config)
    return exit_code


async def _run_database_phase(conn_str: str) -> int:
    """Phase 3 body: database, user and migrations (skipped without a DSN)."""
    if not conn_str:
        print("\n[Step 3/6] No database connection string; skipping database setup.")
        return 0
    return await install_database(conn_str, apply=True)


async def _run_phase(
    state: dict[str, Any],
    config: dict[str, Any],
    completed: list[str],
    name: str,
    skip_banner: str,
    run: Callable[[], Awaitable[int] | int],
) -> int:
    """Run one checkpointed setup phase: skip when completed, else checkpoint.

    A phase that reports a nonzero code is retried on the next run (it is
    not recorded as completed).
    """
    if name in completed:
        print(skip_banner)
        return 0
    result = run()
    if inspect.isawaitable(result):
        result = await result
    exit_code = int(result)
    if not exit_code:
        completed.append(name)
        save_install_state(state, config)
    return exit_code


def _prepare_setup_plan(config: dict[str, Any], fresh: bool, skip_image_verify: bool) -> _SetupPlan:
    """Resolve profile, DSN, compose command and checkpoint state for setup."""
    info = detect_profile()
    profiles = load_installer_profiles(config)
    profile = info["profile"]
    profile_cfg = profiles.get(profile, {})
    recommended_model = profile_cfg.get("model", "nomic-embed-text")

    conn_str = str(config.get("database", {}).get("connection_string", "")) or os.environ.get(
        "CORPUS_KB_DATABASE_URL", ""
    )
    if not conn_str:
        conn_str = "postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb"

    compose_cmd = _find_compose_command()

    if fresh:
        reset_install_state(config)

    state = load_install_state(config)
    # Shared list object with state["completed"]: _run_phase appends into it
    # before each save_install_state, so checkpoints persist (same mechanism
    # as the pre-split inline phases).
    completed: list[str] = state.get("completed", [])

    installer_cfg = config.get("installer", {})
    postgres_image = str(installer_cfg.get("postgres_image", DEFAULT_POSTGRES_IMAGE))
    verify_enabled = bool(installer_cfg.get("verify_image_signature", True))
    return _SetupPlan(
        state=state,
        completed=completed,
        conn_str=conn_str,
        profile=profile,
        recommended_model=recommended_model,
        compose_cmd=compose_cmd,
        postgres_image=postgres_image,
        skip_image_verify=skip_image_verify or not verify_enabled,
    )


def _print_setup_banner(plan: _SetupPlan) -> None:
    """Print the setup header: profile, model, DSN, and checkpoint state."""
    print("\n=== Corpus-KB One-Line Setup ===")
    print(f"Detected profile: {plan.profile}")
    print(f"Recommended embedding model: {plan.recommended_model}")
    print(f"Database connection string: {plan.conn_str}")
    if plan.completed:
        print(f"Checkpoint: {len(plan.completed)}/{len(INSTALL_PHASES)} phases completed")
        print(f"  Completed: {', '.join(plan.completed)}")


def _print_setup_warning() -> None:
    """Print the mutating-actions warning shown before the phases run."""
    print("\nWARNING: setup will start Docker containers, modify Python packages,")
    print("create database objects, and pull Ollama models. Each step requires")
    print("confirmation.\n")


def _setup_phase_steps(
    config: dict[str, Any], conn_str: str, profile: str, with_dev: bool = False
) -> list[tuple[str, str, Callable[[], Awaitable[int] | int]]]:
    """The checkpointed step table: (name, skip banner, runner) in run order.

    The pull pair (images + models) and the compose phase are absent on
    purpose: _run_setup_phases handles them before this table.
    """
    return [
        (
            "python",
            "\n[Step 2/6] Python dependencies already installed; skipping.",
            lambda: install_python_deps(with_dev),
        ),
        (
            "database",
            "\n[Step 3/6] Database already set up; skipping.",
            lambda: _run_database_phase(conn_str),
        ),
        (
            "extensions",
            "\n[Step 4/6] Extensions already verified; skipping.",
            lambda: setup_verify_extensions(conn_str, apply=True),
        ),
        (
            "weights",
            "\n[Step 5b/6] Extraction weights already present; skipping.",
            lambda: setup_pull_weights(apply=True),
        ),
        (
            "config",
            "\n[Step 6/6] User config already written; skipping.",
            lambda: setup_update_config(config, profile, apply=True),
        ),
    ]


async def _run_setup_phases(
    plan: _SetupPlan, config: dict[str, Any], *, build_local: bool, with_dev: bool = False
) -> tuple[int, bool]:
    """Run the pull pair, the compose phase, then every step-table phase.

    Returns (exit_code, fatal); fatal means the image-verify step failed
    and setup must stop (a compose START failure is not fatal — the later
    phases still run, matching the historical behavior).
    """
    if not _verify_image_before_pulls(plan, build_local):
        return 1, True
    exit_code = _run_pull_pair(plan, config, build_local=build_local)
    exit_code |= await _phase_compose(
        plan.state,
        config,
        plan.completed,
        compose_cmd=plan.compose_cmd,
        build_local=build_local,
    )
    for name, skip_banner, step in _setup_phase_steps(
        config, plan.conn_str, plan.profile, with_dev
    ):
        exit_code |= await _run_phase(plan.state, config, plan.completed, name, skip_banner, step)
    return exit_code, False


async def setup_cmd(
    config: dict[str, Any],
    dry_run: bool,
    fresh: bool,
    build_local: bool = False,
    skip_image_verify: bool = False,
    backend: str = "postgres",
    dsn: str = "",
    with_dev: bool = False,
) -> int:
    """One-flow guided setup for the docker-compose stack.

    Steps: cosign image verify (missing cosign warns, W1-a), the
    concurrent pull pair, compose up, the package install (``--with-dev``
    opts into the editable dev install), database + migrations,
    extension verify, extraction weights, and the user config write.
    Completed phases are persisted so interrupted runs can resume with
    ``corpus-kb setup``. Use ``--fresh`` to reset the checkpoint.

    ``backend="duckdb"`` routes the whole run to the no-Docker DuckDB
    path (setup_duckdb.setup_duckdb_cmd): one file, the SQLite event
    sidecar, the fts extension, and the config pair. No checkpoint.
    """
    if backend == "duckdb":
        from corpus_kb._setup.setup_duckdb import setup_duckdb_cmd

        return await setup_duckdb_cmd(config, dry_run=dry_run, dsn_arg=dsn)
    if backend != "postgres":
        print(f"\nERROR: unknown backend {backend!r}. Use postgres or duckdb.")
        return 2

    plan = _prepare_setup_plan(config, fresh, skip_image_verify)
    _print_setup_banner(plan)

    if dry_run:
        setup_print_dry_run_steps(
            plan.compose_cmd, plan.conn_str, plan.profile, build_local=build_local, state=plan.state
        )
        return 0

    _print_setup_warning()

    exit_code, fatal = await _run_setup_phases(
        plan, config, build_local=build_local, with_dev=with_dev
    )
    if not fatal:
        print_next_steps()
    return exit_code


def load_config() -> dict[str, Any]:
    """Load config.yaml from repo root or user home.

    DIVERGENCE (do not swap silently): this loader is CONFIG-FIRST — it
    reads the YAML file as-is and applies NO environment overrides. The
    runtime loader (``corpus_kb.config.load_config``) is ENV-FIRST: it
    merges the CORPUS_KB_* environment variables over the YAML values.
    Keeping the installer config-first is deliberate (review F-1): setup
    must read and write the docker-compose stack targets recorded in
    config.yaml even when the shell exports another CORPUS_KB_DATABASE_URL,
    while doctor's CONNECTION PROBE separately honors the env var (see
    doctor_cmd). Both orderings are pinned in tests/test_installer.py, so a
    future unification cannot drift silently.
    """
    from pathlib import Path

    import yaml

    candidates = [
        Path("config.yaml"),
        DEFAULT_CONFIG_PATH,
    ]
    for path in candidates:
        if path.exists():
            return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {}


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the installer.

    Args:
        argv: Optional argument list. When omitted, ``sys.argv`` is used.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="Corpus-KB installer")
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor_parser = subparsers.add_parser("doctor", help="Read-only system diagnostics")
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        help="Print one machine-readable report (checks + resolved config values)",
    )

    install_parser = subparsers.add_parser("install", help="Install Corpus-KB")
    install_parser.add_argument(
        "--apply",
        action="store_true",
        help="Execute mutating steps (requires confirmation per step)",
    )
    install_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing ~/.corpus-kb/config.yaml",
    )

    setup_parser = subparsers.add_parser(
        "setup",
        help="One-line docker-compose + database + migrations + models setup",
    )
    setup_parser.add_argument(
        "--backend",
        choices=("postgres", "duckdb"),
        default="postgres",
        help=(
            "Storage backend. duckdb = one local file, no Docker: "
            "creates the database file, migrations, event sidecar, and "
            "writes the config pair"
        ),
    )
    setup_parser.add_argument(
        "--dsn",
        default="",
        help="DuckDB file path or duckdb:/// DSN (used with --backend duckdb)",
    )
    setup_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print each setup step without executing",
    )
    setup_parser.add_argument(
        "--fresh",
        action="store_true",
        help="Reset the installer checkpoint and start from phase 1",
    )
    setup_parser.add_argument(
        "--build-local",
        action="store_true",
        help=(
            "Build the Postgres image from docker/postgres/Dockerfile "
            "instead of using the pre-built image"
        ),
    )
    setup_parser.add_argument(
        "--skip-image-verify",
        action="store_true",
        help="Skip cosign verification of the Postgres container image",
    )
    setup_parser.add_argument(
        "--with-dev",
        action="store_true",
        help=("Contributors only: install the editable dev extra instead of the plain package"),
    )

    args = parser.parse_args(argv)
    config = load_config()

    if args.command == "doctor":
        return asyncio.run(doctor_cmd(config, json_output=args.json))
    if args.command == "install":
        return asyncio.run(install_cmd(config, args.apply, args.force))
    if args.command == "setup":
        return asyncio.run(
            setup_cmd(
                config,
                args.dry_run,
                args.fresh,
                args.build_local,
                args.skip_image_verify,
                args.backend,
                args.dsn,
                args.with_dev,
            )
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())


__all__ = [
    "DEFAULT_CONFIG_DIR",
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_OLLAMA_URL",
    "DEFAULT_POSTGRES_IMAGE",
    "EXTENSIONS",
    "EXTENSION_REMEDIATION",
    "INSTALL_PHASES",
    "INSTALL_STATE_FILE_NAME",
    "INSTALL_STATE_VERSION",
    "REPO_ROOT",
    "SETUP_REQUIRED_MODELS",
    "_detect_gpu_vram_gb",
    "_find_compose_command",
    "_install_state_dir",
    "_install_state_path",
    "_run_cmd",
    "_verify_postgres_image",
    "check_extensions",
    "check_ollama",
    "check_postgres",
    "collect_model_consents",
    "confirm",
    "detect_profile",
    "install_database",
    "install_extension_packages",
    "install_ollama_model",
    "install_python_deps",
    "load_install_state",
    "load_installer_profiles",
    "platform",
    "print_doctor_report",
    "print_next_steps",
    "psutil",
    "reset_install_state",
    "save_install_state",
    "setup_compose_pull",
    "setup_print_dry_run_steps",
    "setup_pull_models",
    "setup_start_compose",
    "setup_update_config",
    "setup_verify_extensions",
    "shutil",
    "subprocess",
    "write_config",
]
