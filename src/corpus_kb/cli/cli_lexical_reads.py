"""The ``corpus-kb lexical-similar`` / ``lexical-duplicates`` CLI legs.

The two vector-free read ops (degraded-mode wave 3). The commands call
the ONE shared tool functions, so the ``--json`` envelope matches every
surface exactly. Talks to the configured database directly; no server
needed. HONEST EXIT CODES: ``0`` answered (an empty list is still 0),
``1`` failed, ``3`` not available (lexical-similar: a missing seed) or
the database is unreachable.
"""

from __future__ import annotations

import json

import typer

from corpus_kb.cli.cli_ingest import _load_config, _open_pool, _run_sync

__all__ = ["register"]

_K_OPT = typer.Option(10, "--k", min=1, help="How many rows to return (default: 10)")
_JSON_OPT = typer.Option(False, "--json", help="Machine-readable JSON output")


def register(app: typer.Typer) -> None:
    """Attach the two lexical read commands to the main Typer app."""
    app.command("lexical-similar")(lexical_similar)
    app.command("lexical-duplicates")(lexical_duplicates)


async def _lexical_flow(op: str, kwargs: dict[str, object], json_output: bool) -> int:
    from corpus_kb.errors import CorpusError
    from corpus_kb.tools import lexical_similar_tools

    cfg = _load_config()
    pool = await _open_pool(cfg)
    try:
        result = await getattr(lexical_similar_tools, op)(pool, config=cfg, **kwargs)
    except CorpusError as exc:
        print(f"ERROR: {exc}")
        return 1
    finally:
        await pool.close()
    _emit(result, json_output)
    return _exit_for(result)


def _emit(result: dict[str, object], json_output: bool) -> None:
    """Print the rows, or the exact envelope with --json."""
    if json_output:
        print(json.dumps(result, indent=2, default=str))
        return
    status = str(result.get("status", "error"))
    if status == "unavailable":
        print(f"lexical: {status}")
        reason = result.get("reason")
        if reason:
            print(f"  reason: {reason}")
        remedy = result.get("remedy")
        if reason and remedy:
            print(f"  remedy: {remedy}")
        return
    rows = result.get("result")
    rows = rows if isinstance(rows, list) else []
    hits = [row for row in rows if isinstance(row, dict)]
    for rank, row in enumerate(hits, start=1):
        source = row.get("source") or row.get("chunk_id", "?")
        print(f"{rank}. [{row.get('score', '?')}] {source}  chunk {row.get('chunk_id', '?')}")
    if not hits:
        print("no results")
    if result.get("window_truncated"):
        from corpus_kb.tools.lexical_similar_tools import MAX_CHUNK_WINDOW

        print(f"Note: the corpus filled the chunk window ({MAX_CHUNK_WINDOW} chunks).")
        print("The ranking covered a prefix only; results are partial.")


def _exit_for(result: dict[str, object]) -> int:
    """Map one envelope to the honest exit code."""
    status = str(result.get("status", "error"))
    if status == "unavailable":
        return 3
    return 0 if status == "success" else 1


def lexical_similar(
    chunk_id: str = typer.Argument(..., help="The chunk UUID to search around"),
    k: int = _K_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Find chunks with similar words to one stored chunk (no vectors).

    Runs without Ollama. Exit codes: 0 answered (an empty list is still
    0), 1 failed, 3 not available (the seed chunk is not in the corpus).
    """
    return _run_sync(
        lambda: _lexical_flow("lexical_similar", {"chunk_id": chunk_id, "k": k}, json_output)
    )


def lexical_duplicates(
    k: int = _K_OPT,
    json_output: bool = _JSON_OPT,
) -> int:
    """Rank chunks by near-duplicate word overlap (no vectors).

    Runs without Ollama. Exit codes: 0 answered (an empty list is still
    0), 1 failed, 3 the database is unreachable.
    """
    return _run_sync(lambda: _lexical_flow("lexical_duplicates", {"k": k}, json_output))
