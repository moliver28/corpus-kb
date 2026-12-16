"""The ``guide`` command: a plain-word goal finds the right command.

``guide`` is the novice front door. It is master-level and study-free:
it runs the engine CLI op ``corpus-kb guide`` (no server, no database),
then prints one summary: the top match with its ``why`` lines and its
exact command, the other matches, then the engine's ``next_step``.
Engine-down and malformed output stay honest.

Stdlib only.
"""

from __future__ import annotations

import json
import subprocess

from engine_paths import engine_cli

GUIDE_TIMEOUT_S = 120.0
_DOWN_LINE = "Engine down. Run `corpus-rag status`."
_STATUSES = ("resolved", "ambiguous", "insufficient")


def _why(row: dict) -> str:
    """The ``why`` text, joined when the engine sends a phrase list."""
    why = row.get("why")
    if isinstance(why, (list, tuple)):
        return "; ".join(str(part) for part in why)
    return str(why or "").strip()


def _row_line(row: dict) -> str:
    line = f"  {row.get('name', '?')} (score {row.get('score', '?')})"
    why = _why(row)
    if why:
        line += f" - {why}"
    return line


def _print_guide(envelope: dict) -> int:
    """One deterministic summary from one guide envelope."""
    status = envelope.get("status")
    print(f"Goal: {envelope.get('goal', '?')}")
    rows = envelope.get("matches")
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    if rows:
        top = rows[0]
        print(f"Top match: {top.get('name', '?')} (score {top.get('score', '?')})")
        why = _why(top)
        if why:
            print(f"  Why: {why}")
        print(f"  Run: {top.get('cli', '?')}")
        rest = rows[1:]
        if rest:
            print("Other matches:")
            for row in rest:
                print(_row_line(row))
                cli = row.get("cli")
                if cli:
                    print(f"    Run: {cli}")
    elif status == "insufficient":
        print("No command fits this goal yet.")
    if status == "ambiguous":
        print("More than one command fits. Pick the one that matches your goal.")
    next_step = envelope.get("next_step")
    if next_step:
        print(f"Next step: {next_step}")
    elif status == "insufficient":
        print("Next step: reword the goal, or run `corpus-kb operations` for the full list.")
    return 0


def cmd_guide(args) -> int:
    """Run ``corpus-kb guide`` for one goal and print the plain summary."""
    cli = engine_cli()
    if cli is None:
        print(_DOWN_LINE)
        return 1
    try:
        result = subprocess.run(
            [cli, "guide", args.goal, "--k", str(args.k), "--json"],
            capture_output=True,
            text=True,
            timeout=GUIDE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        print(_DOWN_LINE)
        return 1
    envelope: dict | None = None
    try:
        parsed = json.loads(result.stdout)
        if isinstance(parsed, dict):
            envelope = parsed
    except ValueError:
        envelope = None
    if envelope is not None and envelope.get("status") in _STATUSES:
        return _print_guide(envelope)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:400]
        print(f"not ok: corpus-kb guide failed: {detail}")
        return 2
    print("not ok: corpus-kb guide printed a non-JSON document.")
    return 2
