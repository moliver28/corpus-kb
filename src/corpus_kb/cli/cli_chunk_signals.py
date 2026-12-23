"""The ``corpus-kb coding signals-for-chunk`` read (issue #361).

One command on the existing ``coding`` sub-app: it calls the SAME shared
tool function the MCP, HTTP, and socket surfaces call
(``tools.chunk_signal_tools``), so every surface returns the same
envelope: ``{"status", "result"}``.

HONEST EXIT CODES (stable for scripting): ``0`` the read answered (an
empty list is still 0), ``1`` the read failed, ``3`` the database is
unreachable (the shared plumbing maps connection failures there).
"""

from __future__ import annotations

import json

import typer

from corpus_kb.cli._plumbing import EXIT_FAILED, EXIT_OK
from corpus_kb.cli.cli_ingest import _load_config, _open_pool, _run_sync


def register(app: typer.Typer) -> None:
    """Attach the chunk-signal read to the coding sub-app."""
    app.command("signals-for-chunk")(signals_for_chunk)


async def _signals_flow(
    chunk_id: str,
    code_id: str | None,
    limit: int,
    offset: int,
    json_output: bool,
) -> int:
    from corpus_kb.errors import CorpusError
    from corpus_kb.tools.chunk_signal_tools import signals_for_chunk as tool

    cfg = _load_config()
    pool = await _open_pool(cfg)
    try:
        result = await tool(pool, chunk_id, code_id=code_id, limit=limit, offset=offset)
    except CorpusError as exc:
        print(f"ERROR: {exc}")
        return EXIT_FAILED
    finally:
        await pool.close()
    if json_output:
        # The EXACT tool envelope -- no reshaping, no added keys.
        print(json.dumps(result, indent=2, default=str))
    else:
        rows = result.get("result")
        for row in rows if isinstance(rows, list) else []:
            print(json.dumps(row, default=str))
        if not rows:
            print("no results")
    return EXIT_OK if result.get("status") == "success" else EXIT_FAILED


def signals_for_chunk(
    chunk_id: str = typer.Argument(..., help="The chunk UUID to read signals for"),
    code_id: str = typer.Option(None, "--code-id", help="Only rows for this code"),
    limit: int = typer.Option(100, "--limit", help="Page size (1 to 500)"),
    offset: int = typer.Option(0, "--offset", help="Rows to skip"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> int:
    """List one chunk's stored signals (code, signal, score, detail).

    Talks to the configured database directly; no server needed. Exit
    codes: 0 answered (an empty list is still 0), 1 failed, 3 the
    database is unreachable.
    """
    return _run_sync(lambda: _signals_flow(chunk_id, code_id, limit, offset, json_output))
