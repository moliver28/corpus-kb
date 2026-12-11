"""The prompt-test CLI command (prompt-templating lane).

``corpus-kb coding prompt-test`` — one thin adapter over the ONE shared
tool function (``tools.prompt_test_tools.coding_prompt_test``), the same
function the MCP tool, the socket arm, and the HTTP route serve. The
command splits off ``cli_coding_ops`` because that module sits at its
size ceiling.

HONEST EXIT CODES: ``0`` the command answered, ``1`` any other failure.
The outcome prints as JSON.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer

from corpus_kb.cli.cli_coding_ops import _read_json, _run_tool
from corpus_kb.cli.cli_support import _run_async

__all__ = ["register"]


def _read_text(path: str, what: str) -> str:
    """Load one plain-text file; a readable error, never a traceback."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"ERROR: cannot read {what} file {path}: {exc}")
        raise typer.Exit(1) from exc


def register(coding_app: typer.Typer) -> None:
    """Attach the prompt-test command to the coding group."""

    @coding_app.command("prompt-test")
    def prompt_test(
        codes: str = typer.Option(..., "--codes", help="Codes JSON file (list of code rows)"),
        template: str = typer.Option(
            None, "--template", help="Template file (Jinja2 text); default runs the fixed window"
        ),
        template_text: str = typer.Option(
            None, "--template-text", help="Template text inline; wins over --template"
        ),
        unit_ids: str = typer.Option(None, "--unit-ids", help="JSON file with a chunk id list"),
        sample_n: int = typer.Option(5, "--sample-n", help="Units to sample when no id list"),
        reliability: bool = typer.Option(
            False, "--reliability", help="Add the corpus reliability block"
        ),
        ledger: str = typer.Option(
            None, "--ledger", help="Seeded ledger (JSONL) path for the seeded-error block"
        ),
        remainder_accepted: int = typer.Option(
            0, "--remainder-accepted", help="Accepted count on the unseeded remainder"
        ),
        remainder_total: int = typer.Option(
            0, "--remainder-total", help="Unit count on the unseeded remainder"
        ),
    ) -> int:
        """Run one prompt template over sample units; summarize decisions."""
        from corpus_kb.tools.prompt_test_tools import coding_prompt_test

        if template and template_text:
            raise typer.BadParameter("Use --template or --template-text, not both.")
        kwargs: dict[str, Any] = {
            "codes": _read_json(codes, "codes"),
            "sample_n": sample_n,
            "reliability": reliability,
            "remainder_accepted": remainder_accepted,
            "remainder_total": remainder_total,
        }
        if template_text:
            kwargs["template"] = template_text
        elif template:
            kwargs["template"] = _read_text(template, "template")
        if unit_ids:
            kwargs["unit_ids"] = _read_json(unit_ids, "unit_ids")
        if ledger:
            kwargs["ledger"] = ledger
        return _run_async(_run_tool(coding_prompt_test, kwargs))
