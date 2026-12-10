"""The ingest-run-status command (issue #716): poll one async ingest run.

Lives apart from cli_ingest.py (line ceiling) as its own module; the main
app calls :func:`register` at import.
"""

from __future__ import annotations

import json

import typer

from corpus_kb.cli.cli_ingest import (
    INGEST_EXIT_FAILED,
    INGEST_EXIT_OK,
    TENANT_DEFAULT,
    _load_config,
    _open_pool,
    _run_sync,
)


def ingest_run_status(
    run_id: str = typer.Argument(..., help="The run id the accepted ingest answered."),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> int:
    """Poll one async ingest run: state plus the final envelope.

    Exit codes: 0 ok, 2 unknown run id on this server, 3 config error.
    Runs live in the SERVER process; a fresh CLI process knows no runs,
    so harnesses poll the server surfaces (HTTP, socket, MCP).
    """
    return _run_sync(lambda: _run_status_flow(run_id, json_output))


async def _run_status_flow(run_id: str, json_output: bool) -> int:
    from corpus_kb.errors import NotFoundError
    from corpus_kb.tools.ingest_runs import ingest_run_status

    cfg = _load_config()
    pool = await _open_pool(cfg)
    try:
        report = await ingest_run_status(run_id, pool, cli_config(cfg), TENANT_DEFAULT)
    except NotFoundError as exc:
        print(f"ERROR: {exc}")
        raise typer.Exit(code=INGEST_EXIT_FAILED) from None
    finally:
        await pool.close()
    print(json.dumps(report, indent=2, default=str) if json_output else _human_run(report))
    return INGEST_EXIT_FAILED if str(report.get("state")) == "failed" else INGEST_EXIT_OK


def cli_config(cfg: dict[str, object]) -> dict[str, object]:
    """The config passthrough the shared tool reads (a thin named seam)."""
    return cfg


def _human_run(report: dict[str, object]) -> str:
    """One plain line: run id, state, and the inner status when final."""
    result = report.get("result")
    inner = str(result.get("status")) if isinstance(result, dict) else None
    line = f"{report.get('run_id')}: {report.get('state')}"
    return f"{line} ({inner})" if inner else line


def register(app: typer.Typer) -> None:
    """Attach the run-status command to the main app."""
    app.command("ingest-run-status")(ingest_run_status)
