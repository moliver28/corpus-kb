"""R5 lexical arm evaluation over the shared ``ranked_children`` seam (#196).

Each candidate arm in ``research/lexical_arm.py`` ranks the same labeled
queries through ``research.retrieval.ranked_children`` and is scored with
the U45 metric functions (``research/eval_metrics.py``). The paired
comparison runs through ``eval.stats.compare_all``, so every challenger
gets a Holm-corrected family verdict and an explicit effect size (mean
delta plus per-query wins/losses/ties).

The study never decides by itself: ``adopted`` names a challenger only
when its Holm-corrected outcome on the primary metric (nDCG@10) is
significant, positive, and the run scored at least ``MIN_QUERIES``
queries. Missing ranx p-values return ``insufficient_data`` with the
effect sizes intact — no winner is claimed from a sign test.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from corpus_kb.errors import ValidationError
from corpus_kb.eval.stats import PairOutcome, compare_all
from corpus_kb.projections.research._embed import ResearchEmbedder
from corpus_kb.research.conn import Store
from corpus_kb.research.lexical_arm import BASELINE_ARM, LEXICAL_ARMS, resolve_lexical_arm
from corpus_kb.research.lexical_study_rank import rank_family
from corpus_kb.research.lexical_study_types import (
    DEFAULT_ALPHA,
    DEFAULT_K,
    MIN_QUERIES,
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_SIGNIFICANT_WINNER,
    STATUS_SUCCESS,
    ArmMetrics,
    LexicalOnlyEmbedder,
    LexicalStudyResult,
    StudyQuery,
)
from corpus_kb.research.retrieval_settings import RetrievalSettings

__all__ = [
    "DEFAULT_ALPHA",
    "DEFAULT_K",
    "MIN_QUERIES",
    "STATUS_INSUFFICIENT_DATA",
    "STATUS_NO_SIGNIFICANT_WINNER",
    "STATUS_SUCCESS",
    "ArmMetrics",
    "LexicalOnlyEmbedder",
    "LexicalStudyResult",
    "StudyQuery",
    "evaluate_lexical_arms",
]

PRIMARY_METRIC = "ndcg"
METRIC_ORDER = ("ndcg", "recall", "mrr")
SIGN_TEST_REFUSAL = (
    "the sign test ran (the ranx extra is missing), so no p-value and no"
    " winner can be claimed; install the calibrate extra and retry"
)


def _family(queries: Sequence[StudyQuery], arms: Sequence[str]) -> tuple[str, ...]:
    """Resolve the family with the baseline present, in provided order."""
    if not queries:
        return ()
    family = list(arms) if arms else list(LEXICAL_ARMS)
    if BASELINE_ARM not in family:
        family.append(BASELINE_ARM)
    for arm in family:
        resolve_lexical_arm(arm)
    return tuple(family)


def _refusal(
    *, queries: int, k: int, alpha: float, min_queries: int, reason: str
) -> LexicalStudyResult:
    return LexicalStudyResult(
        status=STATUS_INSUFFICIENT_DATA,
        queries=queries,
        k=k,
        alpha=alpha,
        min_queries=min_queries,
        baseline=BASELINE_ARM,
        reason=reason,
    )


def _choose_winner(primary: Sequence[PairOutcome], summaries: Sequence[ArmMetrics]) -> str | None:
    """Pick the best significant positive challenger on nDCG@10, if any."""
    winners = [outcome for outcome in primary if outcome.significant and outcome.delta > 0]
    if not winners:
        return None
    metrics = {summary.name: summary for summary in summaries}
    best = min(
        winners,
        key=lambda outcome: (
            -metrics[outcome.challenger].ndcg_at_10,
            -metrics[outcome.challenger].recall_at_k,
            outcome.challenger,
        ),
    )
    return best.challenger


async def evaluate_lexical_arms(
    store: Store,
    embedder: ResearchEmbedder,
    queries: Sequence[StudyQuery],
    *,
    tenant_id: UUID,
    project_id: UUID,
    k: int = DEFAULT_K,
    arms: Sequence[str] | None = None,
    settings: RetrievalSettings | None = None,
    alpha: float = DEFAULT_ALPHA,
    min_queries: int = MIN_QUERIES,
) -> LexicalStudyResult:
    """Run the lexical arm family through ``ranked_children`` and compare.

    Refuses below ``min_queries`` labeled queries before touching the
    store. Every candidate scores the SAME query texts; the primary
    nDCG@10 outcomes carry Holm-corrected significance, and recall/MRR
    outcomes ride along for the effect-size report.
    """
    query_texts = [item.query for item in queries]
    if len(set(query_texts)) != len(query_texts):
        raise ValidationError(
            "The study queries contain duplicate text.",
            remediation="Keep one labeled row per query text so pairs stay aligned.",
        )
    if len(queries) < min_queries:
        return _refusal(
            queries=len(queries),
            k=k,
            alpha=alpha,
            min_queries=min_queries,
            reason=(
                f"{len(queries)} labeled queries scored; the study needs at least"
                f" {min_queries} queries for a verdict."
            ),
        )
    family = _family(queries, tuple(arms) if arms is not None else tuple(LEXICAL_ARMS))
    retrieval_settings = settings if settings is not None else RetrievalSettings()
    family_scores, summaries = await rank_family(
        store,
        embedder,
        queries,
        family,
        tenant_id,
        project_id,
        k,
        retrieval_settings,
    )
    metric_outcomes = {
        metric: tuple(compare_all(family_scores, BASELINE_ARM, metric=metric, alpha=alpha))
        for metric in METRIC_ORDER
    }
    primary = metric_outcomes[PRIMARY_METRIC]
    if any(outcome.p_value is None for outcome in primary):
        return LexicalStudyResult(
            status=STATUS_INSUFFICIENT_DATA,
            queries=len(queries),
            k=k,
            alpha=alpha,
            min_queries=min_queries,
            baseline=BASELINE_ARM,
            arms=summaries,
            outcomes=primary,
            metric_outcomes=metric_outcomes,
            reason=SIGN_TEST_REFUSAL,
        )
    chosen = _choose_winner(primary, summaries)
    if chosen is None:
        return LexicalStudyResult(
            status=STATUS_NO_SIGNIFICANT_WINNER,
            queries=len(queries),
            k=k,
            alpha=alpha,
            min_queries=min_queries,
            baseline=BASELINE_ARM,
            arms=summaries,
            outcomes=primary,
            metric_outcomes=metric_outcomes,
            reason="No challenger beat the baseline beyond the corrected bar.",
        )
    return LexicalStudyResult(
        status=STATUS_SUCCESS,
        queries=len(queries),
        k=k,
        alpha=alpha,
        min_queries=min_queries,
        baseline=BASELINE_ARM,
        arms=summaries,
        outcomes=primary,
        metric_outcomes=metric_outcomes,
        adopted=chosen,
    )
