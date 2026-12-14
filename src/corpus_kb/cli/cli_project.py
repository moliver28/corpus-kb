"""Project-table op CLI commands (Track C2).

Six op commands over the shared handlers, mirroring cli_queue's pool
lifecycle but calling the handlers directly (their required ``slug``
sits before any defaulted parameter, so the ``flow`` config-injection
shape does not apply). Imports corpus_kb.cli nowhere, so the import in
cli/__init__ stays acyclic.
"""

from __future__ import annotations

import json

import typer

from corpus_kb.cli._plumbing import _JSON_OPT, _TENANT_OPT, EXIT_FAILED, EXIT_OK


def register(app: typer.Typer) -> None:
    """Attach the project commands to the main Typer app."""
    app.command("project-provision")(project_provision)
    app.command("project-list")(project_list)
    app.command("project-drop")(project_drop)
    app.command("project-claim")(project_claim)
    app.command("project-claim-list")(project_claim_list)
    app.command("project-merge")(project_merge)


def _emit(result: dict[str, object], json_output: bool) -> None:
    if json_output:
        print(json.dumps(result, indent=2, default=str))
        return
    print(f"project: {result.get('status', 'error')}")
    for key in (
        "table",
        "registry_id",
        "backend",
        "already_provisioned",
        "dropped_rows",
        "count",
        "doc_id",
        "project_id",
        "source_project_id",
        "target_project_id",
        "merged",
        "skipped_duplicates",
        "already_claimed",
        "claimed",
    ):
        if key in result:
            print(f"  {key}: {result[key]}")
    entries = result.get("entries")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict):
                if "action" in entry:
                    print(f"  - {entry.get('doc_id')} {entry.get('action')}")
                else:
                    print(f"  - {entry.get('table')} rows={entry.get('row_count')}")


async def _run(
    op_name: str,
    kwargs: dict[str, object],
    json_output: bool,
    module_name: str = "corpus_kb.tools.project_tools",
) -> int:
    """Open the pool (or gateway), call the shared handler, emit, close."""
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


def _dispatch(
    op_name: str,
    kwargs: dict[str, object],
    json_output: bool,
    module_name: str = "corpus_kb.tools.project_tools",
) -> int:
    from corpus_kb.cli.cli_ingest import _run_sync

    return _run_sync(lambda: _run(op_name, dict(kwargs), json_output, module_name))


def project_provision(
    slug: str = typer.Argument(..., help="The project slug, like meeting-notes"),
    project_id: str = typer.Option(
        None,
        "--project-id",
        help="Research project id. corpus-kb research projects prints the list.",
    ),
    description: str = typer.Option(
        None,
        "--description",
        help="One-line project summary stored with the project.",
    ),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Create the raw table for one project slug (idempotent)."""
    kwargs: dict[str, object] = {
        "slug": slug,
        "project_id": project_id,
        "tenant_id": tenant_id,
        "description": description,
    }
    return _dispatch("project_provision", kwargs, json_output)


def project_list(
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """List the provisioned project raw tables with row counts."""
    kwargs: dict[str, object] = {"tenant_id": tenant_id}
    return _dispatch("project_list", kwargs, json_output)


def project_drop(
    slug: str = typer.Argument(..., help="The project slug to drop"),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Drop one project raw table and its registry row."""
    kwargs: dict[str, object] = {"slug": slug, "tenant_id": tenant_id}
    return _dispatch("project_drop", kwargs, json_output)


def project_claim(
    doc_id: str = typer.Argument(..., help="The doc id to claim"),
    slug: str = typer.Argument(..., help="The project slug to claim into"),
    project_id: str = typer.Option(
        None,
        "--project-id",
        help="Research project id. Overrides the slug when set.",
    ),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Claim one stored document into the named project (idempotent)."""
    kwargs: dict[str, object] = {
        "doc_id": doc_id,
        "slug": slug,
        "project_id": project_id,
        "tenant_id": tenant_id,
    }
    return _dispatch("project_claim", kwargs, json_output)


def project_claim_list(
    doc_id: str = typer.Option(None, "--doc-id", help="Filter by doc id"),
    slug: str = typer.Option(None, "--slug", help="Filter by project slug"),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """List the project claims, filtered by doc or project."""
    kwargs: dict[str, object] = {
        "doc_id": doc_id,
        "slug": slug,
        "tenant_id": tenant_id,
    }
    return _dispatch("project_claim_list", kwargs, json_output)


def project_merge(
    source_slug: str = typer.Argument(..., help="The source study slug"),
    target_slug: str = typer.Argument(..., help="The target project slug"),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Merge one source study's claims into the target project."""
    kwargs: dict[str, object] = {
        "source_slug": source_slug,
        "target_slug": target_slug,
        "tenant_id": tenant_id,
    }
    return _dispatch(
        "project_merge",
        kwargs,
        json_output,
        module_name="corpus_kb.tools.merge_tools",
    )
