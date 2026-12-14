"""MCP ask tool: the ONE grounded-answer handler every surface routes through.

UX program Wave 1: ``ask`` composes retrieval, generation, sentence-level
citations, and claim verification into one operation. Built like
``tools/search_tools.py`` + ``tools/query_tools.py``: the stack is built
over the CALLER'S pool (per-call embedder + QueryHandler), the
config-driven judge is wired when ``judge.enabled`` (the verify_answer
rule — without it the verifier would silently abstain on every call),
and the LLM is the never-raises ``LlmHandler`` (a down Ollama degrades
to evidence-only with a note, never an error).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.handlers.query_integrity import attach_trace_id
from corpus_kb.tools._uuid_input import uuid_arg
from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID, load_config_or_pass
from corpus_kb.utils.tracing import SPAN_ASK, span

__all__ = ["ask", "ask_stream"]


async def ask(
    query: str,
    config: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    k: int | None = None,
    pg_pool: asyncpg.Pool | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    """Answer one question from retrieved evidence with cited sentences.

    Delegates to :func:`corpus_kb.ask.compose_answer` — retrieval via
    ``QueryHandler.handle_search_with_meta`` (the same call POST /api/search
    makes, so the honest ``degraded_excluded`` record rides along),
    generation via ``LlmHandler.chat`` at temperature 0, sentence-level
    citation filtering, then optional judge verification. Every surface
    returns the same envelope: ``{"status", "result", "degraded_excluded"}``.
    Honest statuses: ``success``, ``empty`` (no evidence), ``degraded``
    (generation unavailable; evidence only). ``k=None`` (omitted) resolves
    the backend default inside the handler.

    With no ``pg_pool``, a pool is opened from the config's connection
    string and closed after the call (the query_tools convention).

    The whole operation runs inside the ``corpus_kb.ask`` span, so the
    envelope carries ``trace_id`` whenever tracing is enabled (never when
    it is off — the key is absent, not null).
    """
    from corpus_kb.ask.composer import compose_answer
    from corpus_kb.handlers.llm_handler import LlmHandler
    from corpus_kb.handlers.query_handler import QueryHandler
    from corpus_kb.rag import create_embedder
    from corpus_kb.tools.scope_tools import normalize_scope

    normalize_scope(scope)
    tenant = uuid_arg(tenant_id, "tenant_id")
    cfg = load_config_or_pass(config)
    with span(SPAN_ASK):
        from corpus_kb.storage.connect import config_conn_str, open_pool_typed_store

        own_pool: asyncpg.Pool | None = None
        pool = pg_pool
        if pool is None:
            # One opener for both engines (issue #330): the tools dispatch
            # pool-or-gateway at runtime with is_gateway.
            pool = own_pool = await open_pool_typed_store(config_conn_str(cfg))
        try:
            embedder = create_embedder(cfg, pool)
            handler = QueryHandler(pool, embedder, config=cfg)
            bundle = await compose_answer(
                query,
                handler,
                LlmHandler(cfg),
                judge=_resolve_judge(cfg),
                tenant_id=tenant,
                k=k,
                max_sources=_max_sources(cfg),
                scope=scope,
            )
            payload = bundle.to_payload()
            return attach_trace_id(payload)
        finally:
            if own_pool is not None:
                await own_pool.close()


async def ask_stream(
    query: str,
    config: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    k: int | None = None,
    pg_pool: asyncpg.Pool | None = None,
    scope: str | None = None,
) -> AsyncGenerator[object, None]:
    """Stream one grounded answer as delta events, ending with the envelope.

    The streaming twin of :func:`ask` (issue #131): the SAME stack (the
    caller's pool, per-call embedder and ``QueryHandler``, config-driven
    judge) runs through ``compose_answer_stream`` and yields
    ``AskStreamDelta`` events as grounded sentences complete, then one
    ``AskStreamFinal`` carrying the SAME envelope payload ``ask`` returns.
    Surfaces render the deltas; the envelope itself never changes shape.

    Consume fully or close the generator: the generator owns the pool it
    opened, and ``finally`` closes it on exhaust or ``aclose()``.
    """
    from corpus_kb.ask.streaming import compose_answer_stream
    from corpus_kb.handlers.llm_handler import LlmHandler
    from corpus_kb.handlers.query_handler import QueryHandler
    from corpus_kb.rag import create_embedder
    from corpus_kb.tools.scope_tools import normalize_scope

    normalize_scope(scope)
    tenant = uuid_arg(tenant_id, "tenant_id")
    cfg = load_config_or_pass(config)
    with span(SPAN_ASK):
        from corpus_kb.storage.connect import config_conn_str, open_pool_typed_store

        own_pool: asyncpg.Pool | None = None
        pool = pg_pool
        if pool is None:
            pool = own_pool = await open_pool_typed_store(config_conn_str(cfg))
        try:
            embedder = create_embedder(cfg, pool)
            handler = QueryHandler(pool, embedder, config=cfg)
            async for event in compose_answer_stream(
                query,
                handler,
                LlmHandler(cfg),
                judge=_resolve_judge(cfg),
                tenant_id=tenant,
                k=k,
                max_sources=_max_sources(cfg),
                scope=scope,
            ):
                yield event
        finally:
            if own_pool is not None:
                await own_pool.close()


def _resolve_judge(cfg: dict[str, Any]) -> object | None:
    """The config-driven judge, wired when judge.enabled (verify_answer rule)."""
    if not (cfg.get("judge", {}) or {}).get("enabled", False):
        return None
    from corpus_kb.rag.judge import OllamaJudge

    return OllamaJudge(cfg)


def _max_sources(cfg: dict[str, Any]) -> int:
    """The ask.max_sources cap (issue #540), from the typed reader."""
    from corpus_kb.ask.ask_settings import load_ask_settings

    return load_ask_settings(cfg).max_sources
