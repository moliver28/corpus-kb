"""MCP search tools: the ONE search handler every surface routes through.

Wave 2 (zero-drift w2b): search previously had NO tool-layer function —
HTTP and socket both called ``QueryHandler.handle_search_with_meta`` plus
``envelope_to_payload`` directly, and the parity gate pinned that builder.
This module gives the operation its real MCP surface; the parity catalogue
now runs the tool leg through this function. Issue #182 adds the read
pair (``search_similar``/``search_context``): both delegate to the same
handler methods the HTTP routes call, so all surfaces share one envelope.

Same house pattern as ``tools/ingest_tools.py:list_documents``: built over
the CALLER'S pool (the ``get_query_handler`` singleton pins the first pool
it sees, and these tools are handed a pool explicitly).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

    from corpus_kb.rag.embedder import OllamaEmbedder, PgmlEmbedder

from corpus_kb.handlers.query_integrity import SearchEnvelope, envelope_to_payload
from corpus_kb.tools._uuid_input import uuid_arg
from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID, load_config_or_pass

# The honest abstain envelope's strings (degraded-mode G1): the reason
# names the missing capability, the remedy names one repair command.
SIMILAR_SEED_REASON = "the seed chunk has no usable stored vector"
SIMILAR_SEED_REMEDY = "Start Ollama, then run: corpus-kb ingest --reembed"

__all__ = [
    "SIMILAR_SEED_REASON",
    "SIMILAR_SEED_REMEDY",
    "context_payload",
    "search",
    "search_context",
    "search_similar",
]


def _success(result: list[dict[str, object]]) -> dict[str, object]:
    """The success envelope: reason and remedy stay declared but null."""
    return {"status": "success", "result": result, "reason": None, "remedy": None}


# Process-lifetime embedder reuse for the tool/MCP/CLI path (the server
# wiring singleton does not reach here). A fresh embedder per search call
# built a fresh HTTP client per search; the key is the embedding config
# block plus the pool identity, so a changed config builds a fresh
# embedder. Bounded at 8 entries.
_EMBEDDER_CACHE: dict[tuple[int, str], OllamaEmbedder | PgmlEmbedder] = {}
_EMBEDDER_CACHE_MAX = 8


def _shared_embedder(
    cfg: dict[str, Any], pg_pool: asyncpg.Pool | None
) -> OllamaEmbedder | PgmlEmbedder:
    """Return the process-lifetime embedder for one (config, pool) pair."""
    from corpus_kb.rag import create_embedder

    embedding = cfg.get("embedding", {})
    key = (id(pg_pool), json.dumps(embedding, sort_keys=True, default=str))
    cached = _EMBEDDER_CACHE.get(key)
    if cached is not None:
        return cached
    embedder = create_embedder(cfg, pg_pool)
    if len(_EMBEDDER_CACHE) >= _EMBEDDER_CACHE_MAX:
        _EMBEDDER_CACHE.pop(next(iter(_EMBEDDER_CACHE)))
    _EMBEDDER_CACHE[key] = embedder
    return embedder


def _abstain(reason: str, remedy: str) -> dict[str, object]:
    """The honest no-op envelope: one key-set, reason + remedy named."""
    return {"status": "unavailable", "result": [], "reason": reason, "remedy": remedy}


def context_payload(envelope: SearchEnvelope) -> dict[str, object]:
    """Serialize the search_context envelope: declared keys only (W8-3).

    The context op's catalogue row declares ``status``, ``result``, and
    ``degraded_excluded``; ``remedy`` rides only the degraded_empty case
    (the search family's contract shape). The rows themselves never grow a
    degraded flag — the envelope carries the honesty (Law 3).
    """
    payload: dict[str, object] = {
        "status": envelope.status,
        "result": [r.model_dump(mode="json") for r in envelope.results],
        "degraded_excluded": envelope.degraded_excluded.to_dict(),
    }
    if envelope.remedy is not None:
        payload["remedy"] = envelope.remedy
    return payload


async def search(
    pg_pool: asyncpg.Pool,
    query: str,
    config: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    k: int | None = None,
    source_type: str | None = None,
    self_query: bool | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    """Hybrid vector + full-text search with the honest degraded envelope.

    Delegates to ``QueryHandler.handle_search_with_meta`` — the same call
    POST /api/search and the socket ``search`` method make — then serializes
    with ``envelope_to_payload``, so all three surfaces return the same
    envelope: ``{"status", "result", "degraded_excluded"}`` (plus ``remedy``
    only in the degraded_empty case). ``k=None`` (omitted) resolves to
    ``reranking.return_top_k`` inside the handler.

    The handler does NOT build an embedder itself (the server wiring owns
    that job and its comment warns what happens without one): a caller that
    skips it silently loses the vector arm. This entry reuses a
    process-lifetime embedder (see ``_shared_embedder``) so CLI and MCP
    callers get full hybrid search, not FTS-only results.
    """
    from corpus_kb.domain.models import SearchQuery
    from corpus_kb.handlers.query_handler import QueryHandler

    cfg = load_config_or_pass(config)
    embedder = _shared_embedder(cfg, pg_pool)

    search_query = SearchQuery(
        tenant_id=uuid_arg(tenant_id, "tenant_id"),
        query=query,
        k=k,
        source_type=source_type,
        self_query=self_query,
        scope=scope,
    )
    handler = QueryHandler(pg_pool, embedder, config=cfg)
    envelope = await handler.handle_search_with_meta(search_query)
    return envelope_to_payload(envelope)


async def search_similar(
    pg_pool: asyncpg.Pool,
    chunk_id: str,
    config: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    k: int = 10,
    scope: str | None = None,
) -> dict[str, Any]:
    """Find chunks similar to one stored chunk by vector distance.

    Delegates to ``QueryHandler.handle_search_similar`` — the same call
    POST /api/search/similar and the socket ``search_similar`` method
    make — so every surface returns the same envelope:
    ``{"status", "result", "reason", "remedy"}`` (reason and remedy are
    ``None`` on the success path). The seed chunk's STORED vector drives
    the search, so no embedder is built. ``k`` mirrors the catalogue
    row's default of 10 (the typed request model's default).

    Honest abstain (degraded-mode G1): a seed chunk with no usable
    stored vector — no vector row, or a degraded (zero-vector) one —
    cannot drive a distance rank. The op then returns the abstain
    envelope (``status`` ``unavailable`` with reason + remedy) instead
    of a fake ranking or an empty success.
    """
    from corpus_kb.domain.models import SearchSimilarQuery
    from corpus_kb.handlers.query_handler import QueryHandler
    from corpus_kb.handlers.query_lexical_reads import seed_vector_usable
    from corpus_kb.tools.scope_tools import resolve_scope_project_id

    cfg = load_config_or_pass(config)
    tenant = uuid_arg(tenant_id, "tenant_id")
    seed_id = uuid_arg(chunk_id, "chunk_id")
    project_id = await resolve_scope_project_id(pg_pool, str(tenant), scope, register=False)
    if not await seed_vector_usable(pg_pool, tenant_id=str(tenant), chunk_id=str(seed_id)):
        return _abstain(SIMILAR_SEED_REASON, SIMILAR_SEED_REMEDY)
    similar_query = SearchSimilarQuery(
        tenant_id=tenant,
        chunk_id=seed_id,
        k=k,
        scope=scope,
        project_id=project_id,
    )
    handler = QueryHandler(pg_pool, config=cfg)
    results = await handler.handle_search_similar(similar_query)
    return _success([r.model_dump(mode="json") for r in results])


async def search_context(
    pg_pool: asyncpg.Pool,
    query: str,
    config: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    k: int = 5,
    context_chunks: int = 2,
    scope: str | None = None,
) -> dict[str, Any]:
    """Search with the surrounding context chunks attached.

    Delegates to ``QueryHandler.handle_search_context_with_meta`` — the
    same call POST /api/search/context and the socket ``search_context``
    method make — so every surface returns the same envelope via
    :func:`context_payload`: ``{"status", "result", "degraded_excluded"}``
    (plus ``remedy`` only in the degraded_empty case). The context search
    runs the hybrid search arms, so the config-driven embedder is built
    per call like ``search`` does. ``k`` and ``context_chunks`` mirror the
    catalogue row's defaults of 5 and 2 (the typed request model's
    defaults).
    """
    from corpus_kb.domain.models import SearchContextQuery
    from corpus_kb.handlers.query_handler import QueryHandler
    from corpus_kb.rag import create_embedder
    from corpus_kb.tools.scope_tools import normalize_scope

    normalize_scope(scope)
    cfg = load_config_or_pass(config)
    embedder = create_embedder(cfg, pg_pool)
    context_query = SearchContextQuery(
        tenant_id=uuid_arg(tenant_id, "tenant_id"),
        query=query,
        k=k,
        context_chunks=context_chunks,
        scope=scope,
    )
    handler = QueryHandler(pg_pool, embedder, config=cfg)
    envelope = await handler.handle_search_context_with_meta(context_query)
    return context_payload(envelope)
