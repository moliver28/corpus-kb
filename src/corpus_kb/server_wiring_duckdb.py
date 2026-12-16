"""DuckDB server startup — degraded-first bind, background model lane (issue #330).

The Postgres ``startup`` in ``server_wiring.py`` keeps its single-phase
shape; this module carries the ``database.backend: duckdb`` branch,
reordered for Wave 0c: the fast lane binds and serves first, and
``server_wiring_lane`` wires the embedder-backed stack behind the live
server. Every SQL-speaking component takes the one ``SqlGateway``; the
event store is the eventsourcing SQLite recorder file beside it.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from corpus_kb.projections.checkpoint import CheckpointManager
from corpus_kb.projections.dlq import DLQHandler
from corpus_kb.projections.documents_projection import DocumentsProjection
from corpus_kb.projections.embed_projection import EmbedChunksProjection
from corpus_kb.projections.event_reader import EventReader
from corpus_kb.server_wiring_lane import start_model_lane

if TYPE_CHECKING:
    from corpus_kb.rag.embedder import OllamaEmbedder, PgmlEmbedder

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Handlers:
    """The handler objects the background lane publishes."""

    embedder: OllamaEmbedder | PgmlEmbedder
    command_handler: object
    query_handler: object
    router_handler: object


@dataclass(frozen=True)
class _FastLane:
    """The boot-path stack: what serves degraded before the lane wires."""

    command_handler: object
    query_handler: object


@dataclass(frozen=True)
class _Projections:
    """The projection objects the background lane publishes."""

    embed_projection: EmbedChunksProjection
    docs_projection: DocumentsProjection
    event_reader: EventReader


async def startup_duckdb(cfg: dict[str, Any], conn_str: str) -> dict[str, Any]:
    """Serve lexical-only degraded first; the model lane wires in the background.

    Wave 0c boot order: bind + serve the fast lane before anything
    model-shaped loads; the full stack swaps in behind the server
    through ``server_wiring_lane``. Readiness flips to full mode when
    the warm pass proves the model. Envelope honesty keys never change.
    """
    from corpus_kb._setup.version_guard import assert_store_supported
    from corpus_kb.storage.gateway import DuckDbGateway

    # Boot guard (W5-a): a NEWER store refuses, typed, before the gateway opens.
    await assert_store_supported(conn_str, "duckdb")

    gateway = await DuckDbGateway.connect(conn_str)

    fast = await _wire_fast_lane(cfg, gateway)
    http = _wire_http(cfg)
    wired = asyncio.Event()
    services: dict[str, Any] = {
        "pool": None,
        "gateway": gateway,
        # The eventsourcing app is the lane's first wiring step: the
        # command handler resolves it lazily on DuckDB, so no boot-path
        # code needs it before the lane fills this key.
        "app": None,
        "command_handler": fast.command_handler,
        "query_handler": fast.query_handler,
        "embed_projection": None,
        "docs_projection": None,
        "event_reader": None,
        "http_app": http.http_app,
        "socket_server": http.socket_server,
        "config": cfg,
        "rag_backend": None,
        "router_handler": None,
        "ui_mounted": http.ui_mounted,
        "notebooks_mounted": http.notebooks_mounted,
        "lane_task": None,
        "lane_wired": wired,
    }
    services["lane_task"] = start_model_lane(cfg, gateway, conn_str, services, wired)
    logger.info("Degraded-first boot: the lexical lane serves; the model lane wires later.")
    return services


async def _wire_fast_lane(cfg: dict[str, Any], gateway: Any) -> _FastLane:
    """The boot-path stack: lexical query, command handler, idempotency.

    No model lane here: the query handler runs with ``embedder`` None
    (the vector arm abstains, the probe fixture shape). The command
    handler prewarm keeps ingest honest from the first request.
    """
    from corpus_kb.handlers.command_handler import get_command_handler
    from corpus_kb.handlers.idempotency import IdempotencyChecker, set_idempotency_checker
    from corpus_kb.handlers.query_handler import QueryHandler, set_query_handler
    from corpus_kb.rag.reranker import IdentityReranker

    command_handler = get_command_handler(cfg, gateway=gateway)
    # The explicit identity reranker keeps the model lane off the boot
    # path: a None reranker would resolve the configured scorer here.
    query_handler = QueryHandler(gateway, None, reranker=IdentityReranker(), config=cfg)
    set_query_handler(query_handler)
    set_idempotency_checker(IdempotencyChecker(gateway))
    return _FastLane(command_handler=command_handler, query_handler=query_handler)


async def wire_handlers_full(cfg: dict[str, Any], gateway: Any) -> _Handlers:
    """The full handler stack (the background lane's wiring step).

    Mirrors ``server_wiring._wire_handlers``: the shared embedder (the
    gateway builds no pool-backed one, so the Ollama embedder serves),
    the command/query stack, then the graph, tag, versioning, router,
    and coding handlers.
    """
    from corpus_kb.handlers.command_handler import get_command_handler
    from corpus_kb.handlers.idempotency import IdempotencyChecker, set_idempotency_checker
    from corpus_kb.handlers.query_handler import QueryHandler, set_query_handler
    from corpus_kb.rag.embedder_factory import create_embedder
    from corpus_kb.rag.judge import OllamaJudge
    from corpus_kb.rag.reranker import build_reranker
    from corpus_kb.rag.self_query import SelfQueryParser
    from corpus_kb.storage.connect import pg_pool_of

    embedder = create_embedder(cfg, pg_pool_of(gateway))
    reranker = build_reranker(cfg)
    self_query_parser = (
        SelfQueryParser(cfg)
        if (cfg.get("retrieval", {}) or {}).get("self_query", {}).get("enabled", False)
        else None
    )
    judge = OllamaJudge(cfg) if (cfg.get("judge", {}) or {}).get("enabled", False) else None

    command_handler = get_command_handler(cfg, gateway=gateway)
    query_handler = QueryHandler(
        gateway,
        embedder,
        reranker=reranker,
        self_query_parser=self_query_parser,
        judge=judge,
        config=cfg,
    )
    set_query_handler(query_handler)
    set_idempotency_checker(IdempotencyChecker(gateway))

    router_handler = await _wire_aux_handlers(cfg, gateway, embedder, query_handler)
    return _Handlers(
        embedder=embedder,
        command_handler=command_handler,
        query_handler=query_handler,
        router_handler=router_handler,
    )


async def _wire_aux_handlers(cfg: dict[str, Any], gateway: Any, embedder: Any, query_handler: Any):
    """Graph, tag, versioning, router, and coding handlers (Postgres twin)."""
    from corpus_kb.coding.model_tiers import resolve_coder_models
    from corpus_kb.handlers.coding_handler import CodingHandler, set_coding_handler
    from corpus_kb.handlers.graph_handler import GraphHandler, set_graph_handler
    from corpus_kb.handlers.router_handler import RouterHandler, set_router_handler
    from corpus_kb.handlers.tag_handler import TagHandler, set_tag_handler
    from corpus_kb.handlers.versioning_handler import VersioningHandler, set_versioning_handler
    from corpus_kb.storage.graph_factory import create_graph_store

    backend = str((cfg.get("database", {}) or {}).get("backend") or "duckdb")
    graph_store = await create_graph_store(cfg, gateway, backend)
    graph_handler = GraphHandler(graph_store, config=cfg)
    set_graph_handler(graph_handler)
    set_tag_handler(TagHandler(gateway))
    set_versioning_handler(VersioningHandler(gateway))

    router_handler = RouterHandler(
        query_handler, graph_handler, VersioningHandler(gateway), embedder, cfg
    )
    set_router_handler(router_handler)

    coding_cfg = cast(dict[str, Any], cfg.get("coding", {}) or {})
    coder, model = resolve_coder_models(coding_cfg, cfg)
    set_coding_handler(CodingHandler(gateway, embedder, coder=coder, model=model))
    return router_handler


async def wire_projections_full(gateway: Any, app: Any, embedder: Any) -> _Projections:
    """The projections, their reader, and the checkpoint/DLQ singletons."""
    from corpus_kb.domain.application import events_table_name
    from corpus_kb.projections.checkpoint import set_checkpoint_manager
    from corpus_kb.projections.dlq import set_dlq_handler
    from corpus_kb.projections.documents_projection import set_documents_projection
    from corpus_kb.projections.embed_projection import set_embed_projection

    checkpoint_mgr = CheckpointManager(gateway=gateway)
    dlq_handler = DLQHandler(gateway=gateway)
    set_checkpoint_manager(checkpoint_mgr)
    set_dlq_handler(dlq_handler)

    # Shared read path over the eventsourcing lib's events table (the
    # SQLite recorder file on this backend, never a DuckDB table).
    event_reader = EventReader(None, app.mapper, events_table_name(app), recorder=app.recorder)

    embed_projection = EmbedChunksProjection(
        None, embedder, checkpoint_mgr, dlq_handler, gateway=gateway
    )
    set_embed_projection(embed_projection)

    docs_projection = DocumentsProjection(None, checkpoint_mgr, dlq_handler, gateway=gateway)
    set_documents_projection(docs_projection)
    return _Projections(
        embed_projection=embed_projection,
        docs_projection=docs_projection,
        event_reader=event_reader,
    )


def _wire_http(cfg: dict[str, Any]):
    """The HTTP app, the SPA and notebooks mounts, the socket."""
    from corpus_kb.api.http import create_http_app
    from corpus_kb.server_wiring import HttpWiring, wire_notebooks
    from corpus_kb.socket_server_wiring import wired_socket_server
    from corpus_kb.ui.spa import mount_spa

    http_app = create_http_app()
    ui_mounted = mount_spa(http_app, cfg)
    notebooks_mounted = wire_notebooks(http_app, cfg)
    # One socket endpoint per server (issue #348); F3a adds the start
    # token and the store identity (see wired_socket_server).
    socket_server = wired_socket_server(cfg)
    return HttpWiring(
        http_app=http_app,
        socket_server=socket_server,
        ui_mounted=ui_mounted,
        notebooks_mounted=notebooks_mounted,
    )
