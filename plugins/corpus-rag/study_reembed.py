"""The reembed command: rebuild missing vectors for one study.

Split from ``study_admin`` (zero-drift Law 7 size ratchet). Postgres
sends the ``ingest_reembed`` op over HTTP; DuckDB runs the engine CLI
after its server stops, because the file allows one writer. Stdlib only.
"""

from __future__ import annotations

import subprocess

import op_client
import op_runner
import study_commands
import study_config
import study_server


def cmd_reembed(args) -> int:
    """Rebuild missing vectors; DuckDB stops its server first.

    Postgres sends the ``ingest_reembed`` op over HTTP; DuckDB runs the
    engine CLI after the server stops, because the file allows one writer.
    """
    cli = study_commands.require_engine()
    duck_slug, duck_study = study_commands.scoped_study_off(args.study_slug)
    if str(duck_study.get("backend", "")) == "duckdb":
        study_server.stop_before(duck_slug, duck_study, "reembed")
        command = [cli, "ingest-reembed"]
        if args.limit is not None:
            command += ["--limit", str(args.limit)]
        result = subprocess.run(
            command,
            env=study_config.study_env(duck_slug, duck_study),
            capture_output=True,
            text=True,
            timeout=7200,
            check=False,
        )
        output = (result.stdout or result.stderr).strip()
        if output:
            print(output)
        if result.returncode != 0:
            print(f"not ok: reembed failed for '{duck_slug}'.")
            return result.returncode or 1
        return 0
    _cli, slug, study = study_commands.scoped_study(args.study_slug)
    pairs = [] if args.limit is None else [f"limit={args.limit}"]
    try:
        envelope = op_runner.run_op(cli, "ingest_reembed", pairs, study_server.base_url(study))
    except op_runner.OpError as exc:
        print(f"not ok: {exc}")
        return 2
    except op_client.HttpError as exc:
        print(f"not ok: {exc}")
        return 1
    print(
        f"ok: reembed on '{slug}' scanned {envelope.get('scanned')}, "
        f"fixed {envelope.get('fixed')}, failed {envelope.get('failed')}."
    )
    return 0
