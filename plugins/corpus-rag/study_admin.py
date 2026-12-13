"""Study admin commands: provision, doctor, migrate (issue #351).

``provision`` adds one project to the master database. The first call also
creates and migrates the master database, or adopts an existing one. A
later call only adds the project row. The 0.7.x raw-table ``provision`` now lives
as ``raw-provision``; a ``provision`` call that carries ``--project-id``
still routes there, so old scripts do not break silently.

Stdlib only.
"""

from __future__ import annotations

import json
import subprocess
import sys

import study_commands
import study_config
import study_registry
import study_reembed
import study_server

PROVISION_TIMEOUT = 3600
MIGRATE_TIMEOUT = 1800

cmd_reembed = study_reembed.cmd_reembed


def cmd_provision(args) -> int:
    if not study_commands.resolve_slug_arg(args):
        return 2
    if getattr(args, "project_id", None):
        return cmd_raw_provision(args)
    return _provision_study(args)


def _cleanup_hint(backend: str, slug: str) -> str:
    db_file = study_registry.duckdb_file(slug)
    return (
        "Cleanup: delete the created files if any: "
        f"{db_file} (and {db_file}.wal, {db_file}.events.db)."
    )


def _models_stage_failed(engine_output: str) -> bool:
    """True when the quickstart JSON reports FAIL on the models step."""
    try:
        report = json.loads(engine_output)
    except ValueError:
        return False
    steps = report.get("steps") if isinstance(report, dict) else None
    return isinstance(steps, list) and any(
        isinstance(step, dict) and step.get("name") == "models" and step.get("state") == "FAIL"
        for step in steps
    )


def _models_hint() -> str:
    """The degrade fix, worded like the engine's ``start_ollama_steps``.

    The quickstart JSON carries no model names, so the pull line names
    the command shape instead of one line per model.
    """
    return "Start Ollama.\nThen run: corpus-kb models pull <model> for each configured model."


def _provision_study(args) -> int:
    cli = study_commands.require_engine()
    slug = study_registry.slugify(args.slug)
    registry = study_registry.load_registry()
    if slug in registry.get("studies", {}):
        print(f"not ok: a project named '{slug}' already exists. Run `corpus-rag list`.")
        return 1
    existing = registry.get("master")
    if isinstance(existing, dict) and existing.get("backend"):
        backend = str(existing["backend"])
        if args.backend and args.backend != backend:
            print(f"not ok: the master database uses {backend}. Drop --backend {args.backend}.")
            return 2
    else:
        backend = args.backend or study_config.default_backend()
    if backend != "duckdb":
        print("not ok: --backend must be duckdb. The plugin supports only DuckDB.")
        return 2
    master = study_registry.master_row(registry, backend)
    if not master.get("port"):
        master["port"] = study_registry.allocate_port(registry)
    if not master.get("created"):
        code = _create_master(cli, master, backend)
        if code != 0:
            return code
        master["created"] = True
    study_registry.register_study(registry, slug)
    study_registry.save_registry(registry)
    print(f"ok: project '{slug}' is ready in the master database, port {master['port']}.")
    print(f"Database: {study_commands.mask_dsn(str(master['database_url']))}")
    print(f"Make it active: corpus-rag use {slug}")
    return 0


def _create_master(cli: str, master: dict, backend: str) -> int:
    """Create, migrate, or adopt the master database. Run once."""
    db_file = study_registry.duckdb_file()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    command = [cli, "setup", "--backend", "duckdb", "--dsn", str(db_file)]
    if not sys.stdin.isatty():
        # No TTY: pass --yes so the engine's confirm prompt cannot hang.
        command.append("--yes")
    env = study_config.study_env(study_config.MASTER_SLUG, master)
    print(f"Creating the master database on the {backend} backend (port {master['port']})...")
    result = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        timeout=PROVISION_TIMEOUT,
        check=False,
    )
    output = (result.stdout or result.stderr).strip()
    models_failed = backend == "postgres" and _models_stage_failed(output)
    if result.returncode != 0:
        print("not ok: provisioning failed. The engine said:")
        if output:
            print("\n".join(output.splitlines()[-12:]))
        print(_cleanup_hint(backend, study_config.MASTER_SLUG))
        return 1
    return 0


def cmd_raw_provision(args) -> int:
    """The 0.7.x Track C raw table, renamed from ``provision``."""
    if not study_commands.resolve_slug_arg(args):
        return 2
    cli = study_commands.require_engine()
    command = [cli, "project-provision", args.slug, "--json"]
    if args.project_id:
        command += ["--project-id", args.project_id]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    output = (result.stdout or result.stderr).strip()
    if result.returncode != 0:
        print("not ok: project-provision failed.")
        if output:
            print(output)
        print("Fix: run `corpus-kb doctor` and read the lines above.")
        return 1
    try:
        envelope = json.loads(output[output.index("{") :])
    except (ValueError, IndexError):
        print(output)
        return 0
    print(f"ok: raw table {envelope.get('table')} ready on the {envelope.get('backend')} backend.")
    if envelope.get("already_provisioned"):
        print("This project already had its raw table; nothing changed.")
    return 0


def cmd_doctor(args) -> int:
    """Engine diagnostics with the study's database and overlay."""
    cli = study_commands.require_engine()
    slug, study = study_commands.scoped_study_off(args.study_slug)
    study_server.stop_before(slug, study, "doctor")
    result = subprocess.run(
        [cli, "doctor", "--json"],
        env=study_config.study_env(slug, study),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    output = (result.stdout or result.stderr).strip()
    if output:
        print(output)
    if result.returncode == 3:
        print(f"not ok: the '{slug}' database is unreachable.")
        return 3
    if result.returncode != 0:
        print(f"not ok: doctor reported a problem for '{slug}'.")
        return result.returncode or 1
    return 0


def cmd_migrate(args) -> int:
    """Pending migrations for the master database. ``--all`` is an alias."""
    cli = study_commands.require_engine()
    registry = study_registry.load_registry()
    master = study_registry.master_row(registry)
    return _migrate_one(cli, args, study_config.MASTER_SLUG, master)


def _migrate_one(cli: str, args, slug: str, study: dict) -> int:
    """Migrate one database. The slug names it in messages."""
    study_server.stop_before(slug, study, "migrate")
    command = [cli, "migrate", "--json"]
    if getattr(args, "reset_embeddings", False):
        command.append("--reset-embeddings")
    env = study_config.study_env(slug, study)
    if str(study.get("backend", "postgres")) == "postgres":
        # Heavy migrations (015's dedupe, 025's retype) need the bigger
        # session memory. These flags are Postgres-only; duckdb rejects them.
        command += ["--work-mem", "1GB", "--maintenance-work-mem", "1GB"]
        # The engine reads this fallback; argv would show the DSN to every
        # process list for the whole (up to 30 minute) migration.
        env["CORPUS_KB_SUPERUSER_DSN"] = study_config.superuser_dsn()
    result = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        timeout=MIGRATE_TIMEOUT,
        check=False,
    )
    if result.returncode != 0:
        print(f"not ok: migrate failed for '{slug}'.")
        output = (result.stdout or result.stderr).strip()
        if output:
            print("\n".join(output.splitlines()[-8:]))
        return result.returncode or 1
    _print_migrate_report(slug, result.stdout)
    return 0


def _print_migrate_report(slug: str, stdout: str) -> None:
    try:
        report = json.loads(stdout)
    except ValueError:
        print(f"{slug}: migrate finished.")
        return
    applied_now = report.get("applied_now") or []
    pending = report.get("pending") or []
    print(f"{slug}: applied now {len(applied_now)}; pending {len(pending)}.")
    if pending:
        print(f"  Pending: {', '.join(map(str, pending))}")
