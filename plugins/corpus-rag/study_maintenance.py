"""Study maintenance: backup, ops inventory, and the op runner command.

``backup`` copies the DuckDB files after the server stops. It prints the
restore command.

Stdlib only.
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
import subprocess
from pathlib import Path

import op_client
import op_runner
import study_commands
import study_config
import study_registry
import study_server
from engine_paths import plugin_data_dir

BACKUP_TIMEOUT = 3600


def prune_dumps(dest_dir: Path, slug: str, keep: int) -> list[Path]:
    """Delete this study's oldest timestamped dumps, keeping the newest ``keep``.

    Only files named exactly ``<slug>-<YYYYMMDD>T<HHMMSS>.dump`` count. Any
    other name (for example ``<slug>-...-post-corrections.dump``) stays.
    ``keep`` of 0 or less prunes nothing. Returns the removed paths.
    """
    if keep <= 0:
        return []
    pattern = re.compile(re.escape(slug) + r"-\d{8}T\d{6}\.dump")
    dumps = sorted((p for p in dest_dir.iterdir() if pattern.fullmatch(p.name)), reverse=True)
    removed = dumps[keep:]
    for old in removed:
        old.unlink()
    return removed


def prune_copies(dest_dir: Path, db_name: str, keep: int) -> list[Path]:
    """Delete the oldest timestamped DuckDB copies, keeping the newest ``keep`` sets.

    A set is every file copied in one run: ``<db_name>-<stamp><suffix>``. The
    stamp is ``YYYYMMDDTHHMMSS``, so names sort by time. ``keep`` of 0 or less
    prunes nothing. Returns the removed paths.
    """
    if keep <= 0:
        return []
    prefix = f"{db_name}-"
    stamps = sorted(
        {p.name[len(prefix):len(prefix) + 15] for p in dest_dir.glob(f"{prefix}*")
         if len(p.name) >= len(prefix) + 15 and p.name[len(prefix) + 8:len(prefix) + 9] == "T"},
    )
    drop = set(stamps[:-keep]) if len(stamps) > keep else set()
    removed: list[Path] = []
    for path in dest_dir.glob(f"{prefix}*"):
        if path.name[len(prefix):len(prefix) + 15] in drop:
            path.unlink()
            removed.append(path)
    return removed


def _backup_duckdb(slug: str, study: dict, dest_dir, keep: int = 0) -> int:
    study_server.stop_before(slug, study, "backup")
    db_file = study_registry.duckdb_file(slug)
    if not db_file.is_file():
        print(f"not ok: no DuckDB file at {db_file}.")
        return 1
    stamp = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
    copied = []
    for suffix in ("", ".wal", ".events.db"):
        source = Path(str(db_file) + suffix)
        if not source.is_file():
            continue
        dest = dest_dir / f"{db_file.name}-{stamp}{suffix}"
        shutil.copyfile(source, dest)
        copied.append(dest.name)
    print(f"ok: copied {', '.join(copied)} into {dest_dir}.")
    for old in prune_copies(dest_dir, db_file.name, keep):
        print(f"pruned: {old}")
    print("Restore: stop the master server, then copy the files back into")
    print(f"  {db_file.parent}")
    return 0


def cmd_backup(args) -> int:
    """Back up the one master database. Any project slug argument is ignored."""
    slug = study_config.MASTER_SLUG
    study = study_registry.master_row(study_registry.load_registry())
    dest_dir = plugin_data_dir() / "backups" / slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    return _backup_duckdb(slug, study, dest_dir, int(getattr(args, "keep", 0) or 0))


def cmd_ops(args) -> int:
    """The live op inventory, one line per op, with the live count."""
    cli = study_commands.require_engine()
    inventory = op_runner.load_inventory(cli)
    ops = inventory.get("operations", [])
    if args.family:
        ops = [row for row in ops if row.get("family") == args.family]
        if not ops:
            print(f"not ok: no ops in family '{args.family}'. Run `corpus-rag ops`.")
            return 1
    for row in sorted(ops, key=lambda r: (str(r.get("family")), str(r.get("name")))):
        print(f"{row.get('family')}/{row.get('name')}  {row.get('description')}")
    scope = f" in family '{args.family}'" if args.family else ""
    print(f"\n{len(ops)} operations{scope}. Run one: corpus-rag op <name> key=value")
    return 0


def cmd_op(args) -> int:
    """Run any op against the study server, validated against the inventory."""
    cli, _slug, study = study_commands.scoped_study(args.study_slug)
    try:
        envelope = op_runner.run_op(
            cli,
            args.name,
            args.pairs,
            study_server.base_url(study),
            json_blob=args.json,
            project_id=study.get("project_id"),
        )
    except op_runner.OpError as exc:
        print(f"not ok: {exc}")
        return 2
    except op_client.HttpError as exc:
        print(f"not ok: {exc}")
        return 1
    print(json.dumps(envelope, indent=2, default=str))
    status = envelope.get("status", "success")
    return 0 if status == "success" else 1
