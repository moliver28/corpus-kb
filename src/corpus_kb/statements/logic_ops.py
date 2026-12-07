"""Claim-logic operator math (athena spec op 3) — pure functions.

These are operations over EVIDENCE, never over truth-functional
propositions in a closed world. Every operator here keeps that
substrate visible: pooled Beta posteriors over stance evidence rows
(the beliefs model), validity-instant overlap (the cascade's
same-instant rule), and verdict WORDS from the locked NLI judge.

Unsound forms are refused by construction:

  * no P(A)*P(B) and no Fisher-style combination — the components'
    evidence sets overlap, and positively dependent combination
    overstates confidence (Brown 1975 lineage). Evidence-level pooling
    through ``beliefs.math_core.posterior`` is the only approved form.
  * verdict scores stay ordinal; nothing converts them to probability
    (uncalibrated until a calibration set exists).
  * a disjunction over corpus claims is trivially near-true; the op
    reports it with ``unsound: true`` and never computes a posterior.

The one soft constant here (candidate floor, budget) pins the uplevel
prefilter so no unbounded NLI sweep ever runs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from corpus_kb.beliefs.math_core import Evidence, Posterior, posterior
from corpus_kb.conflicts.cascade import CLOCK_SKEW_SECONDS
from corpus_kb.utils.stance import stance_of

Row = dict[str, Any]

# Uplevel prefilter pins (code constants, not knobs): a weak cosine
# floor plus a hard candidate cap bound the judge calls.
UPLEVEL_COSINE_FLOOR = 0.5
UPLEVEL_CANDIDATE_CAP = 20

# Entailment co-occurrence floor: at least this many documents carry
# claim A before P(B|A) is reported (below that it is a guess).
COOCCURRENCE_MIN_DOCS = 10

# Uniform Beta prior for co-occurrence (math_core's pooling form with a
# neutral tenant ratio): pseudo-counts 3/3.
COOCCURRENCE_PRIOR = (3.0, 3.0)


def claim_instant(row: Row) -> datetime | None:
    """The claim instant: valid_at first, then observed_at (the cascade
    rule). Naive datetimes read as UTC so comparisons stay defined."""
    value = row.get("valid_at") or row.get("observed_at")
    if value is None:
        return None
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value  # type: ignore[return-value]


def instants_overlap(a: Row, b: Row) -> bool:
    """True when the two claims assert at the same moment (the cascade's
    same-instant skew rule). Disjoint instants are a REVISION, so a
    conjunction across them is unsound."""
    ta, tb = claim_instant(a), claim_instant(b)
    if ta is None or tb is None:
        return False
    return abs((ta - tb).total_seconds()) <= CLOCK_SKEW_SECONDS


def evidence_item(row: Row) -> Evidence | None:
    """The one stance evidence item a statement carries (None when the
    sentence is stance-free: neutral mass is not negative evidence)."""
    stance = stance_of(str(row.get("text", "")))
    if stance is None:
        return None
    observed = row.get("observed_at") or datetime.now(UTC)
    if isinstance(observed, datetime) and observed.tzinfo is None:
        observed = observed.replace(tzinfo=UTC)
    return Evidence(
        stance=stance,
        weight=float(row.get("confidence") or 0.5),
        observed_at=observed,
    )


def pooled_posterior(
    rows: list[Row], tenant_positive_ratio: float | None, now: datetime
) -> Posterior | None:
    """The exact pooled Beta posterior over the UNION of evidence rows,
    deduplicated by statement_id (double-count-free conjunction)."""
    seen: set[str] = set()
    items: list[Evidence] = []
    for row in rows:
        statement_id = str(row.get("statement_id", ""))
        if statement_id in seen:
            continue
        seen.add(statement_id)
        item = evidence_item(row)
        if item is not None:
            items.append(item)
    if not items:
        return None
    return posterior(items, now=now, tenant_positive_ratio=tenant_positive_ratio)


def p_negative(post: Posterior) -> float:
    """P(negative stance) read straight off the Beta parameters — NOT
    1 - mean of a positive-only readout: neutral mass never counted."""
    total = post.alpha + post.beta
    if total <= 0:
        return 0.5
    return round(post.beta / total, 6)


def co_occurrence_posterior(n_docs_a: int, k_both: int) -> Posterior | None:
    """Beta posterior over P(B present | A present) across documents.

    Alpha counts the documents carrying both claims; beta the documents
    carrying A alone. The floor refuses guesses below the document
    minimum. Labeled conditional co-occurrence by the caller — this is
    support, not logical entailment.
    """
    if n_docs_a < COOCCURRENCE_MIN_DOCS:
        return None
    alpha0, beta0 = COOCCURRENCE_PRIOR
    alpha = alpha0 + k_both
    beta = beta0 + (n_docs_a - k_both)
    total = alpha + beta
    from corpus_kb.beliefs.math_core import beta_interval

    low, high = beta_interval(alpha, beta)
    return Posterior(
        alpha=round(alpha, 6),
        beta=round(beta, 6),
        mean=round(alpha / total, 6),
        interval_low=low,
        interval_high=high,
        evidence_count=n_docs_a,
        era_count=1,
    )


def cosine(a: list[float], b: list[float]) -> float:
    """Plain cosine between two unit vectors (0.0 on degenerate input)."""
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(x * x for x in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    pairs = zip(a, b, strict=False)
    return sum(x * y for x, y in pairs) / (norm_a * norm_b)


def rank_uplevel_candidates(
    rows: list[Row],
    vectors: dict[str, list[float]],
    child_vector: list[float],
) -> list[int]:
    """Same-scope rows above the cosine floor, best first, capped.

    Deterministic: cosine desc, then statement_id asc. The cap bounds
    the NLI budget — no corpus-wide sweeps.
    """
    scored: list[tuple[float, str, int]] = []
    for index, row in enumerate(rows):
        vector = vectors.get(str(row.get("statement_id", "")))
        if vector is None:
            continue
        score = cosine(child_vector, vector)
        if score >= UPLEVEL_COSINE_FLOOR:
            scored.append((-score, str(row.get("statement_id", "")), index))
    scored.sort()
    return [index for _neg, _sid, index in scored[:UPLEVEL_CANDIDATE_CAP]]
