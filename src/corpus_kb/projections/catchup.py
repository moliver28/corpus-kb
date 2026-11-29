"""The ONE projection catch-up for every surface.

Every command that writes events must advance ALL read models through
:meth:`advance_all_projections`: the research projection, the documents
projection, and the chunk-embedding projection. Previously the CLI caught
these up itself while the shared tool layer (MCP/HTTP) skipped them or
advanced only research — the same operation had different post-conditions
per surface. The CLI now shares these tool functions, so every surface
lands identical projections exactly once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.storage.gateway import SqlGateway


async def advance_graph_projections(pool: asyncpg.Pool | SqlGateway, tenant_id: UUID) -> None:
    """Advance the documents projection so graph reads see the last write.

    ``add_entity``/``add_relation`` save events; the graph reads answer
    from the store tables the documents projection folds. The full
    catch-up also sweeps research state and builds embedders. An entity
    write must not need Ollama, so this leg runs the documents fold alone.
    The fold is idempotent catch-up: safe under the server's background
    projection tasks.
    """
    from corpus_kb.config import load_config
    from corpus_kb.domain.application import events_table_name
    from corpus_kb.handlers.research_handler import get_research_handler
    from corpus_kb.projections.checkpoint import CheckpointManager
    from corpus_kb.projections.dlq import DLQHandler
    from corpus_kb.projections.documents_projection import DocumentsProjection
    from corpus_kb.projections.event_reader import EventReader
    from corpus_kb.storage.connect import config_conn_str

    cfg = load_config()
    # Same event-store resolution as :func:`advance_all_projections`: the
    # explicit config DSN pins the reader to the store the pool opened
    # (issue #330), so a stale env var cannot starve it.
    app = get_research_handler(pool, dsn=config_conn_str(cfg)).app
    reader = EventReader(pool, app.mapper, events_table_name(app), recorder=app.recorder)
    checkpoint = CheckpointManager(pool)
    dlq = DLQHandler(pool)
    await DocumentsProjection(pool, checkpoint, dlq).catch_up(reader, tenant_id)


async def advance_all_projections(
    pool: asyncpg.Pool | SqlGateway, tenant_id: UUID, gateway: SqlGateway | None = None
) -> None:
    """Advance research + documents + embeds projections to the event head.

    Reads go through the recorder API (program §7: the event store is
    lib-owned — a SQLite file on the duckdb backend), so the same reader
    serves both backends. ``gateway`` swaps the projection write side; the
    research leg still takes the pool until its own port lands (§13 owns
    that seam), so ``gateway`` stays optional and Postgres keeps its
    resolved ``PostgresGateway`` default.
    """
    from corpus_kb.config import load_config
    from corpus_kb.domain.application import events_table_name
    from corpus_kb.handlers.research_handler import get_research_handler
    from corpus_kb.projections.checkpoint import CheckpointManager
    from corpus_kb.projections.dlq import DLQHandler
    from corpus_kb.projections.documents_projection import DocumentsProjection
    from corpus_kb.projections.embed_projection import EmbedChunksProjection
    from corpus_kb.projections.event_reader import EventReader
    from corpus_kb.projections.research._embed import ResearchEmbedder
    from corpus_kb.projections.research_projection import ResearchProjection
    from corpus_kb.rag import create_embedder
    from corpus_kb.storage.connect import config_conn_str

    cfg = load_config()
    # The event store follows the config DSN — the store this pool opened
    # (issue #330). A bare resolution reads CORPUS_KB_DATABASE_URL first,
    # so a stale env var sent the event writes to another Postgres and
    # starved the reader of the events it must replay.
    app = get_research_handler(pool, dsn=config_conn_str(cfg)).app
    reader = EventReader(pool, app.mapper, events_table_name(app), recorder=app.recorder)
    checkpoint = CheckpointManager(pool, gateway=gateway)
    dlq = DLQHandler(pool, gateway=gateway)
    embedder = ResearchEmbedder(pool, create_embedder(cfg, pool))
    await ResearchProjection(pool, checkpoint, dlq, embedder).catch_up(reader)
    await DocumentsProjection(pool, checkpoint, dlq, gateway=gateway).catch_up(reader, tenant_id)
    await EmbedChunksProjection(
        pool, create_embedder(cfg, pool), checkpoint, dlq, gateway=gateway
    ).catch_up(reader, tenant_id)
