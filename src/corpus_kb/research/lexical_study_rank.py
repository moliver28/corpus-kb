"""Per-arm ranking pass for the R5 lexical arm study (issue #196).

The scoring loop lives here so ``lexical_study`` stays under the
250-line source ceiling. Every candidate ranks through the shared
``research.retrieval.ranked_children`` seam and is reduced to the same
``QueryScore`` rows used by the calibration statistics.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from corpus_kb.eval.scoring import QueryScore
from corpus_kb.projections.research._embed import ResearchEmbedder
from corpus_kb.research.conn import Store
from corpus_kb.research.eval_metrics import _mrr, _ndcg, _recall_k
from corpus_kb.research.lexical_study_types import ArmMetrics, StudyQuery
from corpus_kb.research.retrieval import ranked_children
from corpus_kb.research.retrieval_filters import ResearchQuery
from corpus_kb.research.retrieval_settings import RetrievalSettings

__all__ = ["METRIC_DECIMALS", "NO_HIT_SENTINEL", "rank_family"]

METRIC_DECIMALS = 6
# ranx cannot materialize an empty run list per query; one non-relevant
# sentinel doc scores identically to an empty list on every metric.
NO_HIT_SENTINEL = "__no_hit__"


def _mean(values: list[float]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), METRIC_DECIMALS)


async def rank_family(
    store: Store,
    embedder: ResearchEmbedder,
    queries: Sequence[StudyQuery],
    family: Sequence[str],
    tenant_id: UUID,
    project_id: UUID,
    k: int,
    settings: RetrievalSettings,
) -> tuple[dict[str, list[QueryScore]], tuple[ArmMetrics, ...]]:
    """Score every candidate arm on the same queries, one query at a time."""
    family_scores: dict[str, list[QueryScore]] = {arm: [] for arm in family}
    summaries: list[ArmMetrics] = []
    for arm in family:
        recalls: list[float] = []
        mrrs: list[float] = []
        ndcgs: list[float] = []
        for item in queries:
            query = ResearchQuery(
                query=item.query,
                tenant_id=tenant_id,
                project_id=project_id,
                k=k,
                rerank=False,
                include_exchange_children=True,
                lexical_arm=arm,
            )
            fused = await ranked_children(store, embedder, query, retrieval_settings=settings)
            ranked = [str(row["chunk_id"]) for row in fused]
            recall = _recall_k(ranked, item.relevant, k)
            mrr = _mrr(ranked, item.relevant)
            ndcg = _ndcg(ranked, item.relevant)
            recalls.append(recall)
            mrrs.append(mrr)
            ndcgs.append(ndcg)
            family_scores[arm].append(
                QueryScore(
                    candidate=arm,
                    query=item.query,
                    recall_at_k=recall,
                    mrr=mrr,
                    ndcg_at_10=ndcg,
                    relevant=item.relevant,
                    ranked=tuple(ranked) if ranked else (NO_HIT_SENTINEL,),
                )
            )
        summaries.append(
            ArmMetrics(
                name=arm,
                queries=len(queries),
                recall_at_k=_mean(recalls),
                mrr=_mean(mrrs),
                ndcg_at_10=_mean(ndcgs),
            )
        )
    return family_scores, tuple(summaries)
