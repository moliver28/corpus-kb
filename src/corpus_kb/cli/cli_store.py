"""Gateway-aware store bootstrap for the CLI legs (storage portability).

One bootstrap for the release/report/view CLI commands: the config DSN
resolves to an ``asyncpg`` pool (Postgres — byte-identical to the legacy
``wired_pool`` path) or a :class:`~corpus_kb.storage.gateway.DuckDbGateway`
(``duckdb:///`` DSN, same dispatch the migrate runner uses). The CLI layer
stays storage-blind: commands hand ``wired.store`` to the shared handlers
and render the payload.

``wired_store`` is THE bootstrap now (issue #330): every CLI coroutine
opens its store here, and ``embedder=True`` wires a ``ResearchEmbedder``
on BOTH paths. The Ollama embedder serves DuckDB (the config mix gate
refuses pgml there); Postgres keeps the pool-backed embedder.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, NamedTuple, cast

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import asyncpg

    from corpus_kb.projections.research._embed import ResearchEmbedder
    from corpus_kb.storage.gateway import SqlGateway

#: The DuckDB DSN scheme (``_setup.migrate.DUCKDB_DSN_PREFIX``). A DSN with
#: this prefix names a DuckDB database file; anything else opens as Postgres.
DUCKDB_DSN_PREFIX = "duckdb:///"


class StoreWired(NamedTuple):
    """What one ported CLI coroutine gets from the bootstrap."""

    store: asyncpg.Pool | SqlGateway
    cfg: dict[str, object]
    conn_str: str
    embedder: ResearchEmbedder | None


@asynccontextmanager
async def wired_store(
    *, embedder: bool = False, cfg: dict[str, object] | None = None
) -> AsyncIterator[StoreWired]:
    """Open the configured store (pool or gateway); close it on exit.

    ``embedder=True`` builds a ``ResearchEmbedder`` for the ask/uncoded
    wiring on both paths. The store hands the embedder its SQL session
    (pool wrapper on Postgres, gateway on DuckDB); the Ollama embedder
    serves DuckDB because the config mix gate refuses pgml there.

    Bootstrap failures go through the taxonomy (zero-drift rule 4): an
    unparseable DSN raises ConfigError, an unreachable database raises
    DatabaseUnavailableError, and the gateway's typed lock error passes
    through unchanged.

    F3a routing seam: when a live server serves THIS store (identity
    verified over the socket), this bootstrap refuses with a typed
    ConflictError instead of opening the single-writer file a second
    time. F3b routed the commands that can route generically (the
    ``flow`` runner, the MCP session, the ingest front doors); the
    commands still reaching this bootstrap refuse honestly — zero direct
    opens survive beside a same-store server, routed or refused.
    """
    from corpus_kb.config import load_config
    from corpus_kb.errors import (
        ConfigError,
        CorpusError,
        DatabaseUnavailableError,
        ValidationError,
    )
    from corpus_kb.socket_client import refuse_if_routed

    if cfg is None:
        cfg = load_config()
    await refuse_if_routed(cfg)
    # The reported DSN is the OPENED one: config_conn_str prefixes a bare
    # path when the backend is duckdb, so app/event-store resolution and
    # the handler DSNs follow the same file the store opened (issue #330).
    from corpus_kb.storage.connect import config_conn_str, redact_dsn
    from corpus_kb.utils.pg_driver import require_asyncpg

    conn_str = config_conn_str(cfg)
    if not conn_str:
        db = cast(dict[str, object], cfg.get("database") or {})
        conn_str = str(db.get("connection_string", ""))
    research_embedder: ResearchEmbedder | None = None
    if conn_str.startswith(DUCKDB_DSN_PREFIX):
        from corpus_kb.storage.gateway import DuckDbGateway

        if len(conn_str) <= len(DUCKDB_DSN_PREFIX):
            raise ConfigError(
                "The DuckDB DSN names no file. Use the form duckdb:///C:/data/x.duckdb."
            )
        try:
            store: asyncpg.Pool | SqlGateway = await DuckDbGateway.connect(conn_str)
        except (ValueError, ValidationError) as exc:
            # ValidationError rides here too: the gateway's DSN normalizer
            # now raises the taxonomy (issue #229 wave 2), and the friendly
            # master translation (exit 3) must keep applying to it.
            raise ConfigError(
                f"Connection string {redact_dsn(conn_str)!r} is not a usable duckdb:/// DSN."
                " Use the form duckdb:///C:/data/x.duckdb."
            ) from exc
        except CorpusError:
            raise  # the gateway already typed lock (and other) failures
        except Exception as exc:
            raise DatabaseUnavailableError(
                "The DuckDB database file did not open.",
                remediation="Check the file path in database.connection_string. Then try again.",
            ) from exc
    else:
        if not conn_str:
            raise ConfigError(
                "No database connection string is set."
                " Set CORPUS_KB_DATABASE_URL or database.connection_string."
            )
        pg_driver = require_asyncpg()
        try:
            pool: asyncpg.Pool = await pg_driver.create_pool(conn_str)
        except ValueError as exc:  # asyncpg's DSN parse failures are ValueErrors
            raise ConfigError(
                f"Connection string {redact_dsn(conn_str)!r} is not a usable postgresql:// DSN."
            ) from exc
        except Exception as exc:
            raise DatabaseUnavailableError(
                "The Postgres database did not accept a connection."
            ) from exc
        store = pool
    try:
        # One embedder seam for BOTH engines (the server pattern): the store
        # hands the research embedder its SQL session — pool wrapper on
        # Postgres, the gateway itself on DuckDB (pg_pool_of answers None, so
        # the Ollama embedder serves; the config mix gate refuses pgml there).
        # The build sits inside the try so a construct failure closes the
        # store, not leaks it (issue #523 P3-3).
        if embedder:
            from corpus_kb.projections.research._embed import ResearchEmbedder
            from corpus_kb.rag import create_embedder

            research_embedder = ResearchEmbedder(store, create_embedder(cfg, store))
        yield StoreWired(store=store, cfg=cfg, conn_str=conn_str, embedder=research_embedder)
    finally:
        await store.close()
