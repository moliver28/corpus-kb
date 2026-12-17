"""Manifest-derived CLI commands for the search family (Wave 3).

``register`` attaches the seven search commands to the main Typer app,
derived from the manifest rows (``search_rows``): one flow (config,
pool, tool call, honest exit), one renderer set (``cli_render``), and
per-row command faces. The replaced hand modules (``cli_search``,
``cli_query``, ``cli_lexical_reads``) contributed their help text and
docstrings byte-identical; a parameter's help, flag, and bound come from
its row, so the manifest stays the one place a CLI face changes.

``typer`` imports inside ``register`` (the caller already holds it), and
the CLI plumbing imports sit in the call path — this package's cold
import stays lean (the ``manifest-import`` gate). Monkeypatch note: the
flows read ``cli_ingest._load_config`` / ``._open_pool`` through the
source module at call time, so tests patch ``corpus_kb.cli.cli_ingest``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from corpus_kb.manifest.cli_render import exit_for, render
from corpus_kb.manifest.model import OpRow, ParamRow
from corpus_kb.manifest.search_rows import ROWS_BY_OP

if TYPE_CHECKING:
    from asyncpg import Pool
    from typer import Typer


async def _call_tool(
    row: OpRow, values: dict[str, object], cfg: dict[str, object], pool: Pool
) -> dict[str, object]:
    """The row's tool call: positional pool (or pg_pool kwarg) + options."""
    import importlib

    if row.module is None or row.fn is None:
        raise ValueError(f"Op row {row.op!r} has no tool face")
    fn = getattr(importlib.import_module(row.module), row.fn)
    positional: list[object] = [values[p.name] for p in row.params if p.cli_pos]
    kwargs: dict[str, object] = {}
    for p in row.params:
        if p.cli_style is None or p.cli_pos or p.binding == "tenant":
            continue
        value = values[p.name]
        if p.coerce == "str_list":
            value = list(value) if isinstance(value, list) else []
        kwargs[p.name] = value
    if row.cli_pool == "kw_pg_pool":
        kwargs["pg_pool"] = pool
    else:
        positional.insert(0, pool)
    if row.cli_config:
        kwargs["config"] = cfg
    # The tool layer's contract: one dict envelope per outcome.
    result: dict[str, object] = await fn(*positional, **kwargs)
    return result


async def _flow(row: OpRow, values: dict[str, object], json_output: bool) -> int:
    """One CLI flow: config, pool, tool call, render, honest exit."""
    from corpus_kb.cli.cli_ingest import _load_config, _open_pool
    from corpus_kb.errors import CorpusError

    cfg = _load_config()
    pool = await _open_pool(cfg)
    try:
        result = await _call_tool(row, values, cfg, pool)
    except CorpusError as exc:
        print(f"ERROR: {exc}")
        return 1
    finally:
        await pool.close()
    render(row.label, result, row.renderer, json_output)
    return exit_for(result, row.exit_map)


def _submit(op: str, values: dict[str, object], json_output: bool) -> int:
    """Run one flow through the shared honest-sync plumbing."""
    from corpus_kb.cli.cli_ingest import _run_sync

    return _run_sync(lambda: _flow(ROWS_BY_OP[op], values, json_output))


def register(app: Typer) -> None:
    """Attach the seven search commands to the main Typer app."""
    import typer

    def _row_param(op: str, name: str) -> ParamRow:
        return next(p for p in ROWS_BY_OP[op].params if p.name == name)

    def _arg(param: ParamRow) -> Any:
        return typer.Argument(..., help=param.cli_help)

    def _opt(param: ParamRow) -> Any:
        return typer.Option(
            param.default,
            param.cli_flag or "--" + param.name.replace("_", "-"),
            min=param.cli_min,
            help=param.cli_help,
        )

    def _json() -> Any:
        return typer.Option(False, "--json", help="Machine-readable JSON output")

    r_search = ROWS_BY_OP["search"]
    r_similar = ROWS_BY_OP["search_similar"]
    r_context = ROWS_BY_OP["search_context"]
    r_query = ROWS_BY_OP["query"]
    r_verify = ROWS_BY_OP["verify_answer"]
    r_lexsim = ROWS_BY_OP["lexical_similar"]
    r_lexdup = ROWS_BY_OP["lexical_duplicates"]

    @app.command(r_search.command)
    def search(
        query: str = _arg(_row_param("search", "query")),
        k: int | None = _opt(_row_param("search", "k")),
        source_type: str | None = _opt(_row_param("search", "source_type")),
        scope: str | None = _opt(_row_param("search", "scope")),
        json_output: bool = _json(),
    ) -> int:
        """Search the knowledge base (hybrid vector + full-text).

        Talks to the configured database directly; no server needed. Exit
        codes: 0 answered (a degraded empty answer is still 0; the remedy
        prints), 1 the search failed, 3 the database is unreachable.
        """
        return _submit(
            "search",
            {"query": query, "k": k, "source_type": source_type, "scope": scope},
            json_output,
        )

    @app.command(r_similar.command)
    def search_similar(
        chunk_id: str = _arg(_row_param("search_similar", "chunk_id")),
        k: int = _opt(_row_param("search_similar", "k")),
        scope: str | None = _opt(_row_param("search_similar", "scope")),
        json_output: bool = _json(),
    ) -> int:
        """Find chunks similar to one stored chunk (vector distance).

        Talks to the configured database directly; no server needed. Exit
        codes: 0 answered (an empty list is still 0), 1 failed, 3 not
        available (a seed chunk with no usable vector) or the database is
        unreachable.
        """
        return _submit(
            "search_similar",
            {"chunk_id": chunk_id, "k": k, "scope": scope},
            json_output,
        )

    @app.command(r_context.command)
    def search_context(
        query: str = _arg(_row_param("search_context", "query")),
        k: int = _opt(_row_param("search_context", "k")),
        scope: str | None = _opt(_row_param("search_context", "scope")),
        json_output: bool = _json(),
    ) -> int:
        """Search with the surrounding context chunks attached.

        Talks to the configured database directly; no server needed. Exit
        codes: 0 answered (an empty list is still 0), 1 failed, 3 the
        database is unreachable.
        """
        return _submit(
            "search_context",
            {"query": query, "k": k, "scope": scope},
            json_output,
        )

    @app.command(r_query.command)
    def query(
        question: str = _arg(_row_param("query", "query")),
        k: int | None = _opt(_row_param("query", "k")),
        json_output: bool = _json(),
    ) -> int:
        """Ask one question; the router picks the vector, SQL, or graph backend.

        Exit codes: 0 answered (an honest empty answer is still 0), 1 failed,
        3 the database is unreachable.
        """
        return _submit("query", {"query": question, "k": k}, json_output)

    chunk_ids_opt = _opt(_row_param("verify_answer", "chunk_ids"))

    @app.command(r_verify.command)
    def verify_answer(
        answer: str = _arg(_row_param("verify_answer", "answer")),
        chunk_ids: list[str] | None = chunk_ids_opt,
        json_output: bool = _json(),
    ) -> int:
        """Check each claim of an answer against the cited chunks.

        Exit codes: 0 verified (an abstention is still 0 and is reported),
        1 failed, 3 the database is unreachable.
        """
        return _submit(
            "verify_answer",
            {"answer": answer, "chunk_ids": chunk_ids},
            json_output,
        )

    @app.command(r_lexsim.command)
    def lexical_similar(
        chunk_id: str = _arg(_row_param("lexical_similar", "chunk_id")),
        k: int = _opt(_row_param("lexical_similar", "k")),
        json_output: bool = _json(),
    ) -> int:
        """Find chunks with similar words to one stored chunk (no vectors).

        Runs without Ollama. Exit codes: 0 answered (an empty list is still
        0), 1 failed, 3 not available (the seed chunk is not in the corpus).
        """
        return _submit(
            "lexical_similar",
            {"chunk_id": chunk_id, "k": k},
            json_output,
        )

    @app.command(r_lexdup.command)
    def lexical_duplicates(
        k: int = _opt(_row_param("lexical_duplicates", "k")),
        json_output: bool = _json(),
    ) -> int:
        """Rank chunks by near-duplicate word overlap (no vectors).

        Runs without Ollama. Exit codes: 0 answered (an empty list is still
        0), 1 failed, 3 the database is unreachable.
        """
        return _submit(
            "lexical_duplicates",
            {"k": k},
            json_output,
        )
