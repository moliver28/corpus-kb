"""Statements claim-identity threshold calibration (issue #636 / AM-10).

The statements ops cluster statement texts by raw cosine. That threshold
is encoder-specific (Tacheny, arXiv:2601.16907), so it has its own config
leaf ``statements.tau_dup`` instead of reusing the inductive promote-time
gate ``research.inductive.tau_dup``. The shipped default is the operating
point from the gold-pair study on the shipped embedder
(``docs/research/statements-tau-dup-study.md``).

The pure metric helpers live here so the test can recompute the sweep
from the committed cosine fixture without an Ollama call.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass

# Gold-pair study operating point on qwen3-embedding:4b (2560 dims).
STATEMENTS_TAU_DUP_DEFAULT = 0.91

SWEEP_START = 0.70
SWEEP_STOP = 0.95
SWEEP_STEP = 0.05


@dataclass(frozen=True)
class LabeledPair:
    """One labeled gold pair with its measured cosine similarity."""

    pair_id: str
    label: str
    cosine: float


@dataclass(frozen=True)
class ThresholdMetrics:
    """Precision, recall, and F1 for one threshold over labeled pairs."""

    tau: float
    tp: int
    fp: int
    fn: int
    tn: int
    precision: float
    recall: float
    f1: float

    def as_row(self) -> dict[str, object]:
        """Serializable row for the study artifact."""
        return asdict(self)


def sweep_taus(
    start: float = SWEEP_START, stop: float = SWEEP_STOP, step: float = SWEEP_STEP
) -> tuple[float, ...]:
    """Inclusive threshold grid from ``start`` to ``stop``."""
    count = round((stop - start) / step) + 1
    return tuple(round(start + index * step, 2) for index in range(count))


def score_at(pairs: Sequence[LabeledPair], tau: float) -> ThresholdMetrics:
    """Score a labeled pair set at one cosine threshold."""
    tp = fp = fn = tn = 0
    for pair in pairs:
        predicted = pair.cosine >= tau
        if pair.label == "duplicate":
            if predicted:
                tp += 1
            else:
                fn += 1
        elif predicted:
            fp += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return ThresholdMetrics(tau, tp, fp, fn, tn, precision, recall, f1)


def sweep(pairs: Sequence[LabeledPair], taus: Sequence[float]) -> list[ThresholdMetrics]:
    """One metric row per threshold, in the given threshold order."""
    return [score_at(pairs, tau) for tau in taus]
