"""The op-discovery front door (novice op-discovery program).

Top-level command registered on the main app (see ``register``):
``corpus-kb guide "GOAL"``, one handler — the same shared function the
MCP + HTTP + socket surfaces call.

HONEST EXIT CODES (stable for scripting): ``0`` the command answered —
every status (resolved, ambiguous, insufficient) is an answer — ``1``
the command failed or the request was malformed, ``3`` configuration
state. Mirrors ``cli_analysis_route``. All help text is plain English
(ASD-STE100).
"""

from __future__ import annotations

import json
from typing import Any

import typer

from corpus_kb.cli._plumbing import _JSON_OPT, flow

# Reuse the ingest front door's shared plumbing (same honest-sync rule);
# cli_ingest imports corpus_kb.cli only lazily, so this import is acyclic.
from corpus_kb.cli.cli_ingest import _run_sync

# Every envelope status is an answer: an ambiguous or insufficient
# envelope tells the truth about the goal, so the command succeeded.
_GUIDE_OK_STATUSES = ("resolved", "ambiguous", "insufficient")


def register(app: typer.Typer) -> None:
    """Attach the guide command to the main Typer app."""
    app.command("guide")(guide)


def _guide_emit(result: dict[str, object], json_output: bool) -> None:
    if json_output:
        print(json.dumps(result, indent=2, default=str))
        return
    print(f"guide: {result.get('status', 'error')}")
    matches = result.get("matches")
    if isinstance(matches, list):
        for row in matches:
            if isinstance(row, dict):
                cli = row.get("cli")
                route = f" ({cli})" if isinstance(cli, str) and cli else ""
                print(f"  - {row.get('name')}{route} score {row.get('score')}")
    next_step = result.get("next_step")
    if isinstance(next_step, str):
        print(f"  next: {next_step}")


def guide(
    goal: str = typer.Argument(..., help="Your goal, in plain words"),
    k: int = typer.Option(3, "--k", help="How many matches to list"),
    json_output: bool = _JSON_OPT,
) -> int:
    """Find the operation that fits the goal."""
    kwargs: dict[str, Any] = {"goal": goal, "k": k}
    return _run_sync(
        lambda: flow(
            "guide_tools",
            "guide",
            kwargs,
            json_output,
            _guide_emit,
            ok_statuses=_GUIDE_OK_STATUSES,
        )
    )
