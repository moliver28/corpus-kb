"""Parent-child retrieval over the research read models (todo 12, v5 §6).

Hybrid dense + lexical over retrieval CHILDREN (v5 §5.2: units of kind
answer/question, exchanges of kind qa), fused with the house RRF (the pure
``corpus.rrf_fusion`` port in ``handlers/query_fusion.py``; k from
``retrieval.rrf_k``, default 60 — in-process on BOTH engines since W3-f),
optionally cross-encoder reranked, then mapped to PARENTS (the
exchange, or the sliding window for facilitator-less sources): search
children, return the parent exchange with the question above and the answer
highlighted.

Every query is scoped by tenant (RLS) AND ``project_id``; optional filters:
``source_type`` (documents.source_type), ``speaker_role``, ``doc_ids``,
``topic_id``. Guide-item scoping is DEFERRED (r9: no filter over an
unpopulated column).

QUERY-side embeddings route through ``instruct()`` (Wave-1 Embedder
Protocol): the instruction prefix applies to the query text only; children
were embedded RAW + deterministic-prefix at projection time.

The shared filter compiler, the grain specs, and the query model live in
``research/retrieval_filters.py``, the arm and payload builders in
``research/retrieval_arms.py``, and the reranker seam in
``research/retrieval_rerank.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, cast

from corpus_kb.config import load_config
from corpus_kb.handlers.query_fusion import RowLike, rrf_fuse
from corpus_kb.projections.research._embed import ResearchEmbedder
from corpus_kb.research.child_citations import _child_citations
from corpus_kb.research.citations import Citation, _citations, _meeting_windows, _to_parents
from corpus_kb.research.conn import Store, dialect_of, tenant_scope
from corpus_kb.research.fts_duckdb import ensure_research_fts
from corpus_kb.research.retrieval_arms import (
    _child_uuid,
    _children_from_fused,
    _exchange_arms,
    _exchange_payload,
    _unit_arms,
    _unit_payload,
)
from corpus_kb.research.retrieval_filters import (
    CONFIDENCE_FLOORS,
    ResearchQuery,
    _exchange_filters,
    _Sql,
    _unit_filters,
)
from corpus_kb.research.retrieval_rerank import _rerank, _rerank_children
from corpus_kb.research.retrieval_settings import RetrievalSettings, load_retrieval_settings
from corpus_kb.research.search_settings import (
    PGVECTOR_VERSION_SQL,
    HnswSettings,
    SqlExecutor,
    apply_hnsw_settings,
    load_hnsw_settings,
    supports_iterative_scan,
)

__all__ = [
    "CONFIDENCE_FLOORS",
    "ResearchQuery",
    "_Sql",
    "_child_uuid",
    "_children_from_fused",
    "_exchange_arms",
    "_exchange_filters",
    "_exchange_payload",
    "_unit_arms",
    "_unit_filters",
    "_unit_payload",
    "ranked_children",
    "research_search",
]

logger = logging.getLogger(__name__)

CANDIDATE_MULTIPLIER = 8
RERANK_MIN_CANDIDATES = 30


async def ranked_children(
    store: Store,
    embedder: ResearchEmbedder,
    q: ResearchQuery,
    reranker: object | None = None,
    hnsw_settings: HnswSettings | None = None,
    retrieval_settings: RetrievalSettings | None = None,
) -> list[dict[str, Any]]:
    """Rank retrieval children; return the fused list BEFORE parent mapping.

    This is the ONE rank seam: dense + FTS arms run inside one tenant-scoped
    transaction, then the house RRF fuses them in-process (W3-f). The eval
    runner, the calibration sweeps and :func:`research_search` all rank
    through it, so the numbers they report are the same species by
    construction.
    ``retrieval_settings`` drives the fusion constant (``rrf_k``) and floors
    the per-arm candidate depth (``vector_candidates`` /
    ``lexical_candidates``); ``reranker`` reranks the children when given
    and ``q.rerank`` is set. Rows carry ``chunk_id``, ``score``, and fusion
    metadata; order is fused-score DESC, chunk id ASC (zero-drift rule 9).
    No truncation: callers cut to their own k AFTER any rerank.
    """
    from corpus_kb.rag.embedder import instruct

    config = load_config()
    r_settings = (
        retrieval_settings if retrieval_settings is not None else load_retrieval_settings(config)
    )
    depth = max(
        q.k * CANDIDATE_MULTIPLIER,
        RERANK_MIN_CANDIDATES,
        r_settings.vector_candidates,
        r_settings.lexical_candidates,
    )
    query_vector: list[float] | None = await embedder.embed_cached(q.tenant_id, instruct(q.query))
    settings = hnsw_settings if hnsw_settings is not None else load_hnsw_settings(config)
    duck = dialect_of(store).is_duckdb

    async with tenant_scope(store, q.tenant_id) as conn:
        if not duck:
            version_row = await conn.fetchrow(PGVECTOR_VERSION_SQL)
            extversion = None if version_row is None else str(version_row["extversion"])
            if supports_iterative_scan(extversion):
                await apply_hnsw_settings(cast("SqlExecutor", conn), settings)
        else:
            await ensure_research_fts(conn, debounce_s=r_settings.fts_rebuild_debounce_s)
        dense_units, fts_units = await _unit_arms(
            conn, query_vector, q, depth, r_settings.exact_filter_selectivity_threshold, duck
        )
        dense_ex: list[dict[str, Any]] = []
        fts_ex: list[dict[str, Any]] = []
        if q.include_exchange_children:
            dense_ex, fts_ex = await _exchange_arms(
                conn, query_vector, q, depth, r_settings.exact_filter_selectivity_threshold, duck
            )

    # The fusion is pure compute on the fetched arms: it runs outside the
    # tenant scope so the connection is released before it (W3-f pushdown;
    # the SQL fusion used to hold the transaction through this stage).
    units_fused = _rrf(dense_units, fts_units, depth, r_settings.rrf_k)
    exch_fused = _rrf(dense_ex, fts_ex, depth, r_settings.rrf_k)
    fused = _rrf(units_fused, exch_fused, depth, r_settings.rrf_k)

    if reranker is not None and q.rerank and fused:
        fused = await _rerank_children(q.query, fused, reranker)
    return fused


async def research_search(
    store: Store,
    embedder: ResearchEmbedder,
    q: ResearchQuery,
    reranker: object | None = None,
    hnsw_settings: HnswSettings | None = None,
    retrieval_settings: RetrievalSettings | None = None,
) -> list[Citation]:
    """Search children, return parent citations (small-to-big).

    Ranking runs through :func:`ranked_children` (the one rank seam); this
    function adds the small-to-big parent expansion, the citation fields,
    and the parent-level rerank. ``retrieval.expand_to_parent`` (default
    true) gates the expansion: off, each ranked child renders as its own
    citation row (:func:`_child_citations`); ranking and rerank are
    unchanged. ``hnsw_settings`` (U20) defaults to the ``search.hnsw.*``
    config block; ``retrieval_settings`` (U45/U21) defaults to the
    ``retrieval.*`` block. DuckDB runs the exact-scan twins in
    ``research/retrieval_duckdb.py`` (no pgvector; the fusion is the same
    engine-neutral in-process RRF on both engines since W3-f).
    """
    settings = (
        retrieval_settings
        if retrieval_settings is not None
        else load_retrieval_settings(load_config())
    )
    fused = await ranked_children(
        store, embedder, q, hnsw_settings=hnsw_settings, retrieval_settings=settings
    )
    children = _children_from_fused(fused)
    duck = dialect_of(store).is_duckdb
    async with tenant_scope(store, q.tenant_id) as conn:
        if settings.expand_to_parent:
            windows = await _meeting_windows(conn, children, duck)
            parents = _to_parents(children, windows)
            citations = await _citations(conn, parents, windows, duck)
        else:
            citations = await _child_citations(conn, children, duck)

    if reranker is not None and q.rerank and citations:
        citations = await _rerank(q.query, citations, reranker)
    return citations[: q.k]


def _rrf(
    dense: list[dict[str, Any]],
    lexical: list[dict[str, Any]],
    depth: int,
    rrf_k: int,
) -> list[dict[str, Any]]:
    """Fuse two ranked legs — the ONE fusion, both engines (W3-f pushdown).

    The house RRF used to run as ``corpus.rrf_fusion`` SQL on Postgres (JSONB
    in, fuse, rows back, then a metadata re-attach). W3-f drops the round
    trip: ``handlers/query_fusion.rrf_fuse`` — the exact migration-024 port
    the handler path and the DuckDB twin already run — fuses in-process.
    Byte-identity holds by construction: positional rank contributions
    ``1.0 / (rrf_k + rank)`` in float8, dense leg first, the lexical side
    wins attrs, and the output is the migration-024 total order (fscore
    DESC, chunk id ASC, ``LIMIT depth``). The live-PG parity suite
    (tests/test_rrf_sql.py) pins the SQL function and the port to equal
    output. Golden rule 1: metadata re-attaches in ONE pass — one dict
    copy of the winner, score overwritten, no per-row rebuild.
    """
    if not dense and not lexical:
        return []
    by_uuid = {str(row["chunk_id"]): row for row in dense + lexical}
    fused: list[dict[str, Any]] = []
    # The casts mirror handlers/query_stages.py and the DuckDB twin (dict
    # satisfies RowLike at runtime; positional-only getitem is the gap).
    lex_rows: Sequence[RowLike] = cast("Sequence[RowLike]", lexical)
    dense_rows: Sequence[RowLike] = cast("Sequence[RowLike]", dense)
    for row in rrf_fuse(lex_rows, dense_rows, k=depth, rrf_k=rrf_k):
        cid = str(row.chunk_id)
        meta = by_uuid.get(cid)
        if meta is None:
            item: dict[str, Any] = {
                "chunk_id": cid,
                "text": row.text,
                "source": "",
                "doc_id": str(row.doc_id),
                "score": float(row.score),
            }
        else:
            # The attrs winner IS this arm row (same text/source/doc_id the
            # SQL fusion returned; the key order matches the payload shape),
            # so one copy carries the metadata and only the score moves.
            item = dict(meta)
            item["score"] = float(row.score)
        fused.append(item)
    # Zero-drift determinism (rule 9): fused score DESC, then chunk id ASC.
    # The sort re-asserts the total order so tied rows cannot permute
    # between runs.
    fused.sort(key=lambda item: (-cast("float", item["score"]), str(item["chunk_id"])))
    return fused
