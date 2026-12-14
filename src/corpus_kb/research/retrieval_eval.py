"""U45: retrieval evaluation harness over human-reviewed codings as labels.

Four arms — vector-only, FTS-only, RRF, RRF+reranker — are scored with
recall@k, MRR, nDCG@10 and p95 latency. Relevance labels come ONLY from
human-reviewed assignments (``research_assignments.status IN
('confirmed','overridden')``): a unit is relevant to its code's query
(code name + brief definition). With no reviewed codings every function
returns ``insufficient_data`` — numbers are never fabricated (v8 ground
rule 9).

The vector arm reuses ``research/retrieval.py`` internals so it inherits
the U40 MATERIALIZED-CTE pattern and the tenant/project scoping verbatim.
The metric math lives in ``research/eval_metrics.py`` (one TypeVar keeps
both eval callers on it). ``duck`` arms the exact-scan twins and the pure
RRF port (DuckDB has no pgvector, no ``corpus.rrf_fusion``). Default flips
are NOT decided here: :func:`recommend_default` only speaks when a measured
report proves RRF >= vector-only on recall@k inside the latency budget;
otherwise it reports ``insufficient_data`` and the shipped defaults stand.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

import numpy as np

from corpus_kb.research.conn import SqlConn, Store, dialect_of, tenant_scope
from corpus_kb.research.eval_metrics import _mrr, _ndcg, _ranked_unit_ids, _recall_k
from corpus_kb.research.fts_duckdb import ensure_research_fts
from corpus_kb.research.retrieval import (
    ResearchQuery,
    _rrf,
    _unit_arms,
)
from corpus_kb.research.retrieval_settings import RetrievalSettings

ARMS = ("vector", "fts", "rrf", "rrf_rerank")
INSUFFICIENT_DATA = "insufficient_data"


class _Reranker(Protocol):
    def score(self, query: str, texts: list[str]) -> list[float] | None: ...


class _Embedder(Protocol):
    """Structural slice of ResearchEmbedder the vector arm needs."""

    async def embed_cached(self, tenant_id: UUID, text: str) -> list[float] | None: ...


@dataclass(frozen=True)
class EvalQuery:
    """One labeled query: code-derived text + human-reviewed relevant units."""

    query_id: str
    text: str
    relevant: frozenset[int]


@dataclass(frozen=True)
class ArmMetrics:
    recall_at_k: float
    mrr: float
    ndcg_at_10: float
    p95_latency_ms: float
    n_queries: int


@dataclass(frozen=True)
class EvalReport:
    status: str
    k: int
    arms: dict[str, ArmMetrics] = field(default_factory=dict)


def insufficient_report() -> EvalReport:
    return EvalReport(status=INSUFFICIENT_DATA, k=0, arms={})


async def load_reviewed_labels(pool: Store, tenant_id: str, project_id: str) -> list[EvalQuery]:
    """Derive labeled queries from human-reviewed codings (empty = no data).

    The label read is tenant-scoped; ``project_id`` stays on the entry
    contract for the arms' project scoping downstream.
    """
    async with tenant_scope(pool, tenant_id) as conn:
        rows = await conn.fetch(
            """
            SELECT cr.code_id, cr.name, cr.brief_definition,
                   array_agg(DISTINCT ra.unit_id) AS unit_ids
            FROM research_assignments ra
            JOIN code_registry cr
              ON cr.code_id = ra.code_id AND cr.tenant_id = ra.tenant_id
            WHERE ra.tenant_id = $1 AND ra.status IN ('confirmed', 'overridden')
            GROUP BY cr.code_id, cr.name, cr.brief_definition
            """,
            tenant_id,
        )
    return [
        EvalQuery(
            query_id=str(row["code_id"]),
            text=f"{row['name']}. {row['brief_definition']}",
            relevant=frozenset(int(u) for u in row["unit_ids"]),
        )
        for row in rows
    ]


async def _run_arm(
    arm: str,
    conn: SqlConn,
    query_vector: list[float] | None,
    q: ResearchQuery,
    depth: int,
    reranker: _Reranker | None,
    query_text: str,
    exact_threshold: float,
    rrf_k: int,
    duck: bool = False,
) -> list[int]:
    dense, fts = await _unit_arms(conn, query_vector, q, depth, exact_threshold, duck)
    if arm == "vector":
        return _ranked_unit_ids(dense)
    if arm == "fts":
        return _ranked_unit_ids(fts)
    fused = _rrf(dense, fts, depth, rrf_k)
    if arm == "rrf":
        return _ranked_unit_ids(fused)
    if reranker is None or not fused:
        return _ranked_unit_ids(fused)
    scores = reranker.score(query_text, [str(p["text"]) for p in fused])
    if scores is None:
        return _ranked_unit_ids(fused)
    ranked = sorted(zip(fused, scores, strict=True), key=lambda pair: pair[1], reverse=True)
    return _ranked_unit_ids([payload for payload, _ in ranked])


async def evaluate_arms(
    pool: Store,
    embedder: _Embedder,
    queries: list[EvalQuery],
    tenant_id: str,
    project_id: str,
    settings: RetrievalSettings,
    reranker: _Reranker | None = None,
    k: int = 10,
    arms: tuple[str, ...] = ARMS,
) -> EvalReport:
    """Run the retrieval arms over labeled queries and score them.

    ``insufficient_data`` (empty report) when no labeled queries exist.
    """
    if not queries:
        return insufficient_report()
    from corpus_kb.rag.embedder import instruct
    from corpus_kb.storage.tenant_conn import tenant_connection

    duck = dialect_of(pool).is_duckdb
    depth = max(settings.vector_candidates, k * 2)
    latencies: dict[str, list[float]] = {arm: [] for arm in arms}
    recalls: dict[str, list[float]] = {arm: [] for arm in arms}
    mrrs: dict[str, list[float]] = {arm: [] for arm in arms}
    ndcgs: dict[str, list[float]] = {arm: [] for arm in arms}

    async with tenant_connection(pool, tenant_id) as conn:
        if duck:
            await ensure_research_fts(conn, debounce_s=settings.fts_rebuild_debounce_s)
        for eq in queries:
            q = ResearchQuery(
                query=eq.text,
                tenant_id=UUID(tenant_id),
                project_id=UUID(project_id),
                k=depth,
                rerank=False,
            )
            vector = None
            if arm_needs_vector(arms):
                vector = await embedder.embed_cached(UUID(tenant_id), instruct(eq.text))
            for arm in arms:
                start = time.perf_counter()
                ranked = await _run_arm(
                    arm,
                    conn,
                    vector,
                    q,
                    depth,
                    reranker,
                    eq.text,
                    settings.exact_filter_selectivity_threshold,
                    settings.rrf_k,
                    duck,
                )
                latencies[arm].append((time.perf_counter() - start) * 1000.0)
                recalls[arm].append(_recall_k(ranked, eq.relevant, k))
                mrrs[arm].append(_mrr(ranked, eq.relevant))
                ndcgs[arm].append(_ndcg(ranked, eq.relevant))

    metrics = {
        arm: ArmMetrics(
            recall_at_k=float(np.mean(recalls[arm])) if recalls[arm] else 0.0,
            mrr=float(np.mean(mrrs[arm])) if mrrs[arm] else 0.0,
            ndcg_at_10=float(np.mean(ndcgs[arm])) if ndcgs[arm] else 0.0,
            p95_latency_ms=float(np.percentile(latencies[arm], 95)) if latencies[arm] else 0.0,
            n_queries=len(queries),
        )
        for arm in arms
    }
    return EvalReport(status="ok", k=k, arms=metrics)


def arm_needs_vector(arms: tuple[str, ...]) -> bool:
    return any(arm != "fts" for arm in arms)


def recommend_default(report: EvalReport, latency_budget_ms: float) -> str:
    """Default-flip gate: RRF only when it beats vector-only within budget.

    Anything less is ``insufficient_data`` — the shipped default stays put
    and the decision is documented as pending measurement.
    """
    if report.status != "ok":
        return INSUFFICIENT_DATA
    vector = report.arms.get("vector")
    rrf = report.arms.get("rrf")
    if vector is None or rrf is None or vector.n_queries == 0:
        return INSUFFICIENT_DATA
    rrf_ok = rrf.recall_at_k >= vector.recall_at_k and rrf.p95_latency_ms <= latency_budget_ms
    return "rrf" if rrf_ok else "vector"
