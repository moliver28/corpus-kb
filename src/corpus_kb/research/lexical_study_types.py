"""Data shapes for the R5 lexical arm study (issue #196).

Kept separate from ``lexical_study`` so both modules stay under the
250-line source ceiling. The study result carries the JSON-ready report
body: arm means, ``compare_all`` outcomes with effect sizes, and the
adopt-only-on-significance decision.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from corpus_kb.eval.stats import PairOutcome
from corpus_kb.projections.research._embed import ResearchEmbedder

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
]

DEFAULT_K = 10
DEFAULT_ALPHA = 0.05
MIN_QUERIES = 30
STATUS_SUCCESS = "success"
STATUS_NO_SIGNIFICANT_WINNER = "no_significant_winner"
STATUS_INSUFFICIENT_DATA = "insufficient_data"


@dataclass(frozen=True)
class StudyQuery:
    """One labeled query: text plus the relevant fused child chunk ids."""

    query: str
    relevant: frozenset[str]


@dataclass(frozen=True)
class ArmMetrics:
    """One candidate's mean metrics over the scored queries."""

    name: str
    queries: int
    recall_at_k: float
    mrr: float
    ndcg_at_10: float


@dataclass(frozen=True)
class LexicalStudyResult:
    """The family outcome plus the full paired-statistics evidence."""

    status: str
    queries: int
    k: int
    alpha: float
    min_queries: int
    baseline: str
    arms: tuple[ArmMetrics, ...] = ()
    outcomes: tuple[PairOutcome, ...] = ()
    metric_outcomes: Mapping[str, tuple[PairOutcome, ...]] = field(default_factory=dict)
    adopted: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        """JSON-ready report body: arms, effect sizes, and the decision."""
        return {
            "status": self.status,
            "queries": self.queries,
            "k": self.k,
            "alpha": self.alpha,
            "min_queries": self.min_queries,
            "baseline": self.baseline,
            "arms": [asdict(arm) for arm in self.arms],
            "outcomes": [asdict(outcome) for outcome in self.outcomes],
            "metric_outcomes": {
                metric: [asdict(outcome) for outcome in outcomes]
                for metric, outcomes in sorted(self.metric_outcomes.items())
            },
            "adopted": self.adopted,
            "reason": self.reason,
        }


class LexicalOnlyEmbedder(ResearchEmbedder):
    """Abstaining embedder: the dense arm skips, isolating the lexical arm."""

    def __init__(self) -> None:  # codeql[py/missing-call-to-init]: ignore
        # The abstainer never loads a model, so it defines the embedder
        # contract fields directly; the base __init__ requires a live store
        # or gateway (resolve_store raises typed on neither) that the
        # lexical arm would never use.
        self.model = "lexical-only"
        self.model_revision = "lexical-only"
        self.target_dimensions = 1024

    async def embed_cached(self, tenant_id: Any, text: str) -> list[float] | None:
        return None
