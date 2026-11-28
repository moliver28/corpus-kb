"""Statement-atom CLI commands (Living Corpus W2 + claim ops).

Five commands over the shared handlers, mirroring cli_conflicts: they
reuse the cli_ingest plumbing and import corpus_kb.cli nowhere, so the
import in cli.py stays acyclic.
"""

from __future__ import annotations

import json
from typing import Any

import typer

from corpus_kb.cli._plumbing import _JSON_OPT, _TENANT_OPT, flow
from corpus_kb.cli.cli_ingest import _run_sync


def register(app: typer.Typer) -> None:
    """Attach the five statement commands to the main Typer app."""
    app.command("statements-list")(statements_list)
    app.command("statements-timeline")(statements_timeline)
    app.command("statements-saturation")(statements_saturation)
    app.command("statements-merge")(statements_merge)
    app.command("statements-logic")(statements_logic)


def _emit(result: dict[str, object], json_output: bool) -> None:
    if json_output:
        print(json.dumps(result, indent=2, default=str))
        return
    print(f"statements: {result.get('status', 'error')}")
    rows = result.get("statements", [])
    if isinstance(rows, list):
        for row in rows[:10]:
            if isinstance(row, dict):
                print(f"  [{row.get('template_id')}] {row.get('text')}")
    scopes = result.get("scopes", [])
    if isinstance(scopes, list):
        for scope in scopes[:8]:
            if isinstance(scope, dict):
                print(
                    f"  scope {scope.get('scope_id')}: {scope.get('verdict')}"
                    f" (coverage {scope.get('coverage')}, docs {scope.get('documents')})"
                )
    for key in ("n_groups", "n_absorbed", "reduction_ratio"):
        if key in result:
            print(f"  {key}: {result[key]}")
    operator = result.get("operator")
    if operator:
        inner = result.get("result")
        if isinstance(inner, dict):
            print(f"  {operator}: {inner.get('status')}")


def statements_list(
    tenant_id: str = _TENANT_OPT,
    template_id: str = typer.Option(None, "--template", help="Filter by claim template id"),
    document_id: str = typer.Option(None, "--document-id", help="Filter by document"),
    limit: int = typer.Option(50, "--limit", help="Max rows to return"),
    json_output: bool = _JSON_OPT,
) -> int:
    """List statement atoms newest-first."""
    kwargs: dict[str, Any] = {
        "tenant_id": tenant_id,
        "template_id": template_id,
        "document_id": document_id,
        "limit": limit,
    }
    return _run_sync(
        lambda: flow("statements_tools", "statements_list", kwargs, json_output, _emit)
    )


def statements_timeline(
    tenant_id: str = _TENANT_OPT,
    text_query: str = typer.Option(None, "--text", help="Substring to match"),
    limit: int = typer.Option(200, "--limit", help="Max rows to return"),
    json_output: bool = _JSON_OPT,
) -> int:
    """Chronological statement history — the belief-history view."""
    kwargs = {
        "tenant_id": tenant_id,
        "text_query": text_query,
        "limit": limit,
    }
    return _run_sync(
        lambda: flow("statements_tools", "statements_timeline", kwargs, json_output, _emit)
    )


def statements_saturation(
    tenant_id: str = _TENANT_OPT,
    project_id: str = typer.Option(None, "--project-id", help="One master-topology project"),
    template_id: str = typer.Option(None, "--template", help="Filter by claim template id"),
    json_output: bool = _JSON_OPT,
) -> int:
    """Report claim-space saturation (read-only)."""
    kwargs = {"tenant_id": tenant_id, "project_id": project_id, "template_id": template_id}
    return _run_sync(
        lambda: flow("statements_tools", "statements_saturation", kwargs, json_output, _emit)
    )


def statements_merge(
    tenant_id: str = _TENANT_OPT,
    project_id: str = typer.Option(None, "--project-id", help="One master-topology project"),
    template_id: str = typer.Option(None, "--template", help="Filter by claim template id"),
    write: bool = typer.Option(False, "--write", help="Refused: write mode is not shipped"),
    json_output: bool = _JSON_OPT,
) -> int:
    """Plan the minimal claim set (dry run only)."""
    kwargs = {
        "tenant_id": tenant_id,
        "project_id": project_id,
        "template_id": template_id,
        "write": write,
    }
    return _run_sync(
        lambda: flow("statements_tools", "statements_merge", kwargs, json_output, _emit)
    )


def statements_logic(
    operator: str = typer.Argument(
        ..., help="conjunction|disjunction|entailment|uplevel|negation|contradiction"
    ),
    statement_a: str = typer.Option(None, "--statement-a", help="Statement id A"),
    statement_b: str = typer.Option(None, "--statement-b", help="Statement id B"),
    tenant_id: str = _TENANT_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Run one claim-logic operator (read-only)."""
    kwargs = {
        "tenant_id": tenant_id,
        "operator": operator,
        "statement_a": statement_a,
        "statement_b": statement_b,
    }
    return _run_sync(
        lambda: flow("statements_tools", "statements_logic", kwargs, json_output, _emit)
    )
