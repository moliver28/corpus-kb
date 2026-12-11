"""Study lifecycle commands and shared resolution helpers (issue #351).

Every per-project command resolves the engine and the project (4-step
selection) and turns the master server up when it needs HTTP. Errors
raise ``CommandError``; ``main`` prints them as one honest line.

Stdlib only.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import sys

import op_client
import study_config
import study_locks
import study_registry
import study_server
from engine_paths import engine_cli, engine_root, plugin_data_dir

NOT_FOUND = (
    "Corpus-KB engine not found. Searched the engine_root userConfig, $CORPUS_KB_REPO, "
    "a dev checkout two folders up, and <state>/engine. "
    "See docs/PLUGIN.md in the repository for install steps."
)


class CommandError(Exception):
    """A user-facing command failure; main prints the message."""


def require_engine() -> str:
    """The engine CLI command line, or a typed error."""
    root = engine_root()
    if root is None:
        raise CommandError(NOT_FOUND)
    cli = engine_cli(root)
    if cli is None:
        raise CommandError(
            f"Engine checkout found at {root}, but no corpus-kb command in it "
            "or on PATH.\nFix: run `uv sync --frozen --extra dev` inside that checkout."
        )
    return cli


def scoped_study(slug_arg: str | None, ensure_server: bool = True) -> tuple[str, dict, str]:
    """Engine CLI plus the selected study, ready to use.

    By default it turns the master server up. Returns ``(cli, slug, study)``.
    """
    cli = require_engine()
    registry = study_registry.load_registry()
    slug, study = study_registry.resolve_study(registry, slug_arg)
    if ensure_server:
        study = study_server.ensure_running(cli, registry, slug, study)
    return cli, slug, study


def scoped_study_off(slug_arg: str | None) -> tuple[str, dict]:
    """The selected study without touching any server."""
    return study_registry.resolve_study(study_registry.load_registry(), slug_arg)


def mask_dsn(dsn: str) -> str:
    """Hide the password part of a DSN before printing it."""
    return re.sub(r"(://[^:@/]+:)[^@]+(@)", r"\1***\2", dsn)


def cmd_list(_args) -> int:
    registry = study_registry.load_registry()
    studies = registry.get("studies", {})
    if not studies:
        print("No projects yet. Create one: corpus-rag provision <slug>")
        return 0
    master = study_registry.master_row(registry)
    port = int(master.get("port") or 0)
    up = study_server.pid_alive(master.get("pid")) and study_server.probe(port, timeout=2.0)
    print(
        f"Master: {master.get('backend', 'duckdb')}  port {port}  "
        f"{'up' if up else 'down'}  {mask_dsn(str(master.get('database_url', '')))}"
    )
    active = registry.get("active")
    for slug in sorted(studies):
        mark = "*" if slug == active else " "
        print(f"{mark} {slug}")
    print("\n* marks the active project.")
    return 0


def resolve_slug_arg(args) -> bool:
    """Fill the slug positional from ``-p/--study-slug``; False when both empty (#638 F13).

    The provision/use/raw-provision/backup verbs accept both forms: the
    positional stays for back-compat, the flag matches the other data
    verbs. ``study_slug_flag`` does not exist on verbs without the flag,
    so every read is a getattr default. The caller answers the usage
    exit when this returns False.
    """
    flag = getattr(args, "study_slug_flag", None)
    slug = flag or getattr(args, "slug", None) or getattr(args, "study_slug", None)
    if flag and getattr(args, "slug", None) is None:
        args.slug = flag
    if flag and getattr(args, "study_slug", None) is None:
        args.study_slug = flag
    if not slug:
        print("not ok: give a study slug (positional or -p/--study-slug).")
    return bool(slug)


def cmd_use(args) -> int:
    if not resolve_slug_arg(args):
        return 2
    study_registry.mutate_registry(lambda registry: study_registry.set_active(registry, args.slug))
    print(f"Active study: {args.slug}")
    return 0


def cmd_serve(args) -> int:
    _cli, slug, study = scoped_study(args.study_slug)
    print(
        f"The master server serves project '{slug}' on http://127.0.0.1:{study.get('port')} "
        f"(pid {study.get('pid')})."
    )
    return 0


def cmd_stop(_args) -> int:
    registry = study_registry.load_registry()
    master = study_registry.master_row(registry)
    if study_server.stop_study(study_config.MASTER_SLUG, master):
        study_registry.save_registry(registry)
        print("Stopped the master server. It served every project.")
    else:
        print("The master server is not running.")
    return 0


def cmd_connect(_args) -> int:
    """One MCP entry that pins the master database."""
    root = engine_root()
    cli = engine_cli(root) if root is not None else None
    command = cli if cli else "corpus-kb"
    if cli is None:
        print(NOT_FOUND, file=sys.stderr)
        print("Printing a config that expects `corpus-kb` on PATH.", file=sys.stderr)
    registry = study_registry.load_registry()
    master = study_registry.master_row(registry)
    env = {
        key: value
        for key, value in study_config.study_env(study_config.MASTER_SLUG, master).items()
        if key.startswith("CORPUS_KB_")
    }
    config = {
        "mcpServers": {
            "corpus-kb": {"command": command, "args": ["--transport", "stdio"], "env": env}
        }
    }
    print(json.dumps(config, indent=2))
    return 0


_REACHABILITY_CHECKS = {"DuckDB file lock", "DuckDB file read", "database config pair"}


def _doctor_from_running_server(study: dict) -> subprocess.CompletedProcess[str] | None:
    """Ask the running server. A second doctor process cannot open a DuckDB file it holds."""
    port = int(study.get("port") or 0)
    if not port or not study_server.probe(port):
        return None
    try:
        body = op_client.get_json(study_server.base_url(study) + "/api/doctor", timeout=60)
    except (op_client.HttpError, ValueError):
        return None
    report = body.get("result")
    if not isinstance(report, dict):
        return None
    down = any(
        check.get("status") == "fail" and check.get("name") in _REACHABILITY_CHECKS
        for check in report.get("storage_checks") or []
    )
    return subprocess.CompletedProcess(
        ["GET /api/doctor"], 3 if down else 0, json.dumps({"checks": report}), ""
    )


def _run_doctor_json(cli: str, slug: str, study: dict) -> subprocess.CompletedProcess[str]:
    live = _doctor_from_running_server(study)
    if live is not None:
        return live
    return subprocess.run(
        [cli, "doctor", "--json"],
        env=study_config.study_env(slug, study),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _print_hook_errors() -> None:
    log = plugin_data_dir() / "hook-errors.jsonl"
    try:
        count = len(log.read_text(encoding="utf-8").splitlines())
    except OSError:
        return
    if count:
        print(f"New hook errors: {count} (see {log}).")


def _print_since_last_status() -> None:
    path = plugin_data_dir() / "since_status.json"
    counts = {"ingested": 0, "failed": 0}
    if path.is_file():
        with contextlib.suppress(OSError, ValueError):
            counts.update(json.loads(path.read_text(encoding="utf-8")))
    print(f"Since last status: {counts['ingested']} ingested, {counts['failed']} failed.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ingested": 0, "failed": 0}), encoding="utf-8")


def cmd_status(args) -> int:
    """Per-study status with the false-ok fix (issue #351).

    The study's doctor decides the verdict; exit 3 means unreachable and
    the report says so. The DuckDB lock held by the study's own server is
    expected (issue #638); the holder PID decides. Counts come from /api/stats.
    """
    cli = require_engine()
    registry = study_registry.load_registry()
    try:
        slug, study = study_registry.resolve_study(registry, args.study_slug)
    except study_registry.RegistryError as exc:
        root = engine_root()
        if root is not None:
            print(f"Engine: {root}")
        raise CommandError(str(exc)) from exc
    print(f"Project: {slug} ({study.get('project_id')})")
    print(f"Database: {mask_dsn(str(study.get('database_url', '')))} ({study.get('backend')})")
    doctor = _run_doctor_json(cli, slug, study)
    note = study_locks.lock_note(doctor.stdout, study)
    if doctor.returncode == 3 and note is None:
        print("not ok: the study database is unreachable.")
        return 1
    if note is not None:
        print(note)
    if doctor.returncode != 0 and note is None:
        print("not ok: doctor reported a problem.")
        output = (doctor.stdout or doctor.stderr).strip()
        if output:
            print("\n".join(output.splitlines()[-10:]))
        return 1
    _print_doctor_warnings(doctor.stdout)
    study = study_server.ensure_running(cli, registry, slug, study)
    try:
        suffix = f"?scope={slug}"
        stats = op_client.get_json(
            study_server.base_url(study) + "/api/stats" + suffix, timeout=30
        )
    except op_client.HttpError as exc:
        print(f"not ok: the master server answered but stats failed: {exc}")
        return 1
    for key in ("documents", "chunks", "chunks_vectors", "entities", "relations", "tags"):
        if key in stats:
            print(f"{key}: {stats[key]}")
    _print_queue_count(study)
    _print_hook_errors()
    _print_since_last_status()
    print("ok: the study answers.")
    return 0


def _print_doctor_warnings(doctor_json: str) -> None:
    """Print the Ollama degrade line when the doctor report warns.

    The doctor JSON lists checks; the Ollama check is WARN when the
    embedder is down.
    """
    try:
        report = json.loads(doctor_json)
    except ValueError:
        return
    checks = report.get("checks") if isinstance(report, dict) else None
    for check in checks if isinstance(checks, list) else []:
        if (
            isinstance(check, dict)
            and check.get("name") == "Ollama"
            and check.get("level") == "WARN"
        ):
            print("Ollama is down; keyword search only. Start it, then re-run status.")
            return


def _print_queue_count(study: dict) -> None:
    """Best-effort queue line; the queue wave owns the full picture."""
    try:
        report = op_client.post_json(
            study_server.base_url(study) + "/api/queue/status", {"limit": 200}, timeout=30
        )
    except (op_client.HttpError, ValueError):
        return
    rows = report.get("result")
    if isinstance(rows, list):
        print(f"Queue: {len(rows)} row(s).")
