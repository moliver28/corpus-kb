"""The ``corpus-kb models`` front door (perf program W1-d).

One Typer sub-app, three commands — ``models pull|list|use`` — each a
thin adapter over the shared handlers in ``tools/models_tools.py`` (the
same functions the MCP and HTTP surfaces call).

HONEST EXIT CODES: ``0`` the command answered (success, the honest
idle/no-target outcome, and a refused flip — the envelope names the
migration command), ``1`` the pull failed, ``3`` unknown target. Every
outcome is PRINTED or emitted as ``--json``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import typer

from corpus_kb.cli._plumbing import EXIT_CONFIG, EXIT_FAILED, EXIT_OK

ModelsOp = Callable[..., Awaitable[dict[str, Any]]]

app = typer.Typer(help="Model provisioning and switching (pull / list / use).")


def register(parent: typer.Typer) -> None:
    """Attach the models commands to the main Typer app."""
    parent.add_typer(app, name="models")
    app.command("pull")(pull)
    app.command("list")(list_models)
    app.command("use")(use)


def _emit(result: dict[str, Any], json_output: bool) -> None:
    if json_output:
        print(json.dumps(result, indent=2, default=str))
        return
    status = str(result.get("status", "error"))
    target = str(result.get("target") or result.get("model") or "")
    print(f"models: {status}" + (f" ({target})" if target else ""))
    notes = str(result.get("notes") or result.get("refused_reason") or "")
    if notes:
        print(f"  {notes}")
    if result.get("fix"):
        print(f"  fix: {result['fix']}")
    if result.get("models") is not None:
        rows = result["models"]
        if isinstance(rows, list):
            print(
                "  RAM cost is the steady-state resident estimate;"
                " on unified-memory machines it is the same budget."
            )
            for row in rows:
                if isinstance(row, dict):
                    mark = "x" if row.get("installed") else " "
                    line = (
                        f"  [{mark}] {row.get('id')}: {row.get('target')}"
                        f" (ram {row.get('ram_gb')} GB, disk {row.get('disk_gb')} GB)"
                    )
                    if row.get("pullable") is False:
                        line += " [placeholder: the upstream tag is missing today]"
                    print(line)


def _exit_for(result: dict[str, Any]) -> int:
    status = str(result.get("status", "error"))
    if status in ("success", "idle", "refused"):
        return EXIT_OK
    if status == "unknown_target":
        return EXIT_CONFIG
    return EXIT_FAILED


def _finish(code: int) -> int:
    """Honest exit: typer ignores plain int returns, so non-zero must raise."""
    if code:
        raise typer.Exit(code=code)
    return EXIT_OK


def _load_config() -> dict[str, Any]:
    from corpus_kb.config import load_config

    cfg: dict[str, Any] = dict(load_config())
    return cfg


async def _run(op: ModelsOp, target: str) -> dict[str, Any]:
    return await op(None, _load_config(), target=target)


async def _run_list(op: ModelsOp, limit: int) -> dict[str, Any]:
    return await op(None, _load_config(), limit=limit)


def pull(
    target: str = typer.Argument("", help="Model id or extra (see: models list)"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> int:
    """Provision one model or extra; downloads resume; offline is a note.

    Exit codes: 0 pulled (or the idle no-target answer), 1 the pull
    failed, 3 unknown target.
    """
    from corpus_kb.tools.models_tools import models_pull

    result = asyncio.run(_run(models_pull, target))
    _emit(result, json_output)
    return _finish(_exit_for(result))


def list_models(
    limit: int = typer.Option(100, "--limit", min=1, help="How many rows to show"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> int:
    """Known models with installed state, native width, RAM, disk."""
    from corpus_kb.tools.models_tools import models_list

    result = asyncio.run(_run_list(models_list, limit))
    _emit(result, json_output)
    return EXIT_OK


def use(
    target: str = typer.Argument("", help="Model id (see: models list)"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> int:
    """Flip the configured model; refuses width mismatches.

    Exit codes: 0 flipped (or refused — the envelope names the migration
    command), 1 the config write failed (the fix names the manual edit),
    3 unknown target.
    """
    from corpus_kb.tools.models_tools import models_use

    result = asyncio.run(_run(models_use, target))
    _emit(result, json_output)
    return _finish(_exit_for(result))


__all__ = ["app", "register"]
