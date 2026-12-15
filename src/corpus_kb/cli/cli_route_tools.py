"""The route/reference/dedup-retro CLI commands (GAP-01 rows 1-2).

Three commands over the shared wrappers in tools.route_tools, mirroring
cli_project's pool lifecycle (the _dispatch/_emit helpers move wholesale).
Imports corpus_kb.cli nowhere, so the import in cli/__init__ stays acyclic.
"""

from __future__ import annotations

import json

import typer

from corpus_kb.cli._plumbing import _JSON_OPT, _TENANT_OPT, EXIT_FAILED, EXIT_OK


def register(app: typer.Typer) -> None:
    """Attach the three commands to the main Typer app."""
    app.command("project-route")(project_route)
    app.command("project-reference")(project_reference)
    app.command("dedup-retro")(dedup_retro)


def _emit(result: dict[str, object], json_output: bool) -> None:
    if json_output:
        print(json.dumps(result, indent=2, default=str))
        return
    print(f"route: {result.get('status', 'error')}")
    for key in (
        "active_project_id",
        "active_project_slug",
        "changed",
        "count",
        "scanned",
        "backfilled",
        "already_hashed",
        "skipped_no_text",
        "duplicate_groups",
    ):
        if key in result:
            print(f"  {key}: {result[key]}")
    entries = result.get("entries")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict):
                label = str(entry.get("action") or entry.get("source_type") or "")
                print(f"  - {entry.get('doc_id')} {label}")


async def _run(
    op_name: str,
    kwargs: dict[str, object],
    json_output: bool,
    module_name: str,
) -> int:
    """Open the pool (or gateway), call the shared wrapper, emit, close."""
    from importlib import import_module

    from corpus_kb.cli import cli_ingest
    from corpus_kb.errors import CorpusError

    cfg = cli_ingest._load_config()
    pool = await cli_ingest._open_pool(cfg)
    try:
        handler = getattr(import_module(module_name), op_name)
        result = await handler(pool, **kwargs)
    except CorpusError as exc:
        print(f"ERROR: {exc}")
        if exc.remediation:
            print(f"  {exc.remediation}")
        return EXIT_FAILED
    finally:
        await pool.close()
    _emit(result, json_output)
    return EXIT_OK


def _dispatch(op_name: str, kwargs: dict[str, object], json_output: bool) -> int:
    from corpus_kb.cli.cli_ingest import _run_sync

    module = "corpus_kb.tools.route_tools"
    return _run_sync(lambda: _run(op_name, dict(kwargs), json_output, module))


def project_route(
    slug: str = typer.Argument(None, help="Set this project active. Omit to read."),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Get or set the tenant's active project binding."""
    kwargs: dict[str, object] = {"slug": slug, "tenant_id": tenant_id}
    return _dispatch("project_route", kwargs, json_output)


def project_reference(
    slug: str = typer.Argument(..., help="The project slug to read references for"),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """List the documents one project references through its claims."""
    kwargs: dict[str, object] = {"slug": slug, "tenant_id": tenant_id}
    return _dispatch("project_reference", kwargs, json_output)


def dedup_retro(
    scope: str = typer.Option(None, "--scope", help="Limit the scan to one project slug"),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Backfill missing content hashes and report duplicate groups."""
    kwargs: dict[str, object] = {"scope": scope, "tenant_id": tenant_id}
    return _dispatch("dedup_retro", kwargs, json_output)
