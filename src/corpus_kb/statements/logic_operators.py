"""Claim-logic operator bodies (athena spec op 3) — pure over inputs.

Each function takes pre-fetched rows plus the seams (judge, embedder,
reads) and returns the operator's result dict. The evidence clock is
PINNED to the data (the latest observed_at of its own evidence rows),
so repeated runs answer byte-identical envelopes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from corpus_kb.analysis.nli_contract import NliError
from corpus_kb.beliefs.math_core import Posterior, posterior
from corpus_kb.beliefs.rebuild import build_evidence

from . import logic_ops
from . import logic_reads as reads

Row = dict[str, Any]
JudgeFn = Any  # async (premise, hypothesis) -> verdict word; raises NliError
EmbedFn = Any  # async (text) -> unit vector or None

_ENTAILMENT_CAVEAT = "Conditional co-occurrence is support, not logical entailment."


def clock_of(rows: list[Row]) -> datetime:
    """The pinned evidence clock: the latest claim instant of the inputs."""
    stamps = [logic_ops.claim_instant(row) for row in rows]
    seen = [s for s in stamps if s is not None]
    if not seen:
        return datetime(1970, 1, 1)
    return max(seen)


def post_dict(post: Posterior, clock: datetime) -> dict[str, object]:
    """The posterior summary block (clock stated, never hidden)."""
    return {
        "alpha": post.alpha,
        "beta": post.beta,
        "mean": post.mean,
        "interval_low": post.interval_low,
        "interval_high": post.interval_high,
        "evidence_count": post.evidence_count,
        "clock": clock.isoformat(),
    }


def ref(row: Row) -> dict[str, str]:
    return {"statement_id": str(row.get("statement_id", "")), "text": str(row.get("text", ""))}


def bundle_posterior(
    evidence_rows: list[Row], statement_id: str, ratio: float | None
) -> tuple[Posterior | None, int]:
    """The statement's own evidence set: its belief bundle, recomputed
    exactly as the beliefs rebuild does, pinned to the bundle clock."""
    for bundle in build_evidence(evidence_rows):
        ids = {sid for (_ev, sid) in bundle.items if sid}
        if statement_id in ids:
            items = [ev for ev, _sid in bundle.items]
            clock = max(ev.observed_at for ev in items)
            return posterior(items, now=clock, tenant_positive_ratio=ratio), len(items)
    return None, 0


def conjunction(a: Row, b: Row, evidence_rows: list[Row]) -> dict[str, object]:
    """Joint evidence: pool BOTH rows' items. Never P(A)*P(B)."""
    overlap = logic_ops.instants_overlap(a, b)
    if not overlap:
        return {
            "status": "unsound",
            "overlap": False,
            "reason": "The claim instants are disjoint. A revision is not a joint claim.",
            "components": {"a": ref(a), "b": ref(b)},
        }
    ratio = reads.tenant_positive_ratio(evidence_rows)
    clock = clock_of([a, b])
    pooled = logic_ops.pooled_posterior([a, b], ratio, clock)
    if pooled is None:
        return {
            "status": "not_computable",
            "overlap": True,
            "reason": "No stance evidence in the components.",
            "components": {"a": ref(a), "b": ref(b)},
            "evidence_count": 0,
        }
    return {
        "status": "ok",
        "overlap": True,
        "components": {"a": ref(a), "b": ref(b)},
        "posterior": post_dict(pooled, clock),
    }


def disjunction(a: Row, b: Row, evidence_rows: list[Row]) -> dict[str, object]:
    """REPORT-ONLY, ``unsound: true``: trivially near-true; no combined posterior."""
    ratio = reads.tenant_positive_ratio(evidence_rows)
    components: dict[str, object] = {}
    for name, row in (("a", a), ("b", b)):
        post, count = bundle_posterior(evidence_rows, str(row.get("statement_id", "")), ratio)
        components[name] = {
            "ref": ref(row),
            "posterior": post_dict(post, clock_of([row])) if post else None,
            "evidence_count": count,
        }
    return {
        "status": "ok",
        "unsound": True,
        "reason": "A corpus disjunction is trivially near-true. No combined posterior exists.",
        "components": components,
    }


async def entailment(
    pool: Any, tenant_id: str, a: Row, b: Row, judge: JudgeFn
) -> dict[str, object]:
    """Two labeled judgments: the NLI edge (verdict word only) plus the
    conditional co-occurrence Beta over documents."""
    verdict: str | None = None
    degraded: str | None = None
    if judge is not None:
        try:
            verdict = await judge(str(a.get("text", "")), str(b.get("text", "")))
        except NliError as exc:
            degraded = exc.kind
    docs_a = await reads.fetch_documents_for_hash(pool, tenant_id, str(a.get("statement_hash", "")))
    docs_b = await reads.fetch_documents_for_hash(pool, tenant_id, str(b.get("statement_hash", "")))
    both = len(set(docs_a) & set(docs_b))
    support: dict[str, object] = {"documents_with_a": len(docs_a), "documents_with_b": len(docs_b)}
    post = logic_ops.co_occurrence_posterior(len(docs_a), both)
    if post is None:
        support["status"] = "insufficient_evidence"
    else:
        support["status"] = "ok"
        support["documents_with_both"] = both
        support["posterior"] = post_dict(post, clock_of([a, b]))
    return {
        "status": "unavailable" if degraded else "ok",
        "degraded": degraded,
        "components": {"a": ref(a), "b": ref(b)},
        "nli_verdict": verdict,
        "nli_scores_uncalibrated": True,
        "co_occurrence": support,
        "caveat": _ENTAILMENT_CAVEAT,
    }


async def uplevel(
    pool: Any,
    tenant_id: str,
    child: Row,
    parent: Row | None,
    judge: JudgeFn,
    embed_fn: EmbedFn,
) -> dict[str, object]:
    """Parent candidates among EXISTING live statements only; a proposal
    becomes a claim only through a human decision."""
    proposals: list[dict[str, object]] = []
    human_note = "A proposal becomes a claim only through a human decision."
    if parent is not None:
        if judge is not None:
            try:
                verdict = await judge(str(parent.get("text", "")), str(child.get("text", "")))
                if verdict == "ENTAIL":
                    proposals.append({"parent": ref(parent), "verdict": verdict})
            except NliError:
                pass
        status = "ok" if proposals else "not_computable"
        return {"status": status, "proposals": proposals, "note": human_note}
    if judge is None:
        return {"status": "not_computable", "proposals": [], "note": "The judge was unavailable."}
    scope = await reads.fetch_scope_rows(
        pool,
        tenant_id,
        template_id=str(child.get("template_id", "")),
        exclude_statement_id=str(child.get("statement_id", "")),
    )
    child_vector = await embed_fn(str(child.get("text", "")))
    if not child_vector:
        note = "The child vector was unavailable."
        return {"status": "not_computable", "proposals": [], "note": note}
    vectors: dict[str, list[float]] = {}
    for row in scope:
        vec = await embed_fn(str(row.get("text", "")))
        if vec:
            vectors[str(row.get("statement_id", ""))] = vec
    for index in logic_ops.rank_uplevel_candidates(scope, vectors, child_vector):
        row = scope[index]
        try:
            verdict = await judge(str(row.get("text", "")), str(child.get("text", "")))
        except NliError:
            continue
        if verdict == "ENTAIL":
            proposals.append({"parent": ref(row), "verdict": verdict})
    return {"status": "ok", "proposals": proposals, "note": human_note}


def negation(
    target: Row, evidence_rows: list[Row], flags: list[Row], min_signals: int
) -> dict[str, object]:
    """P(negative) off the Beta parameters, never 1 - positive-only: neutral
    mass is not negative evidence. The weak-supervision floor gates it."""
    target_id = str(target.get("statement_id", ""))
    mine = [f for f in flags if target_id in (str(f.get("a", "")), str(f.get("b", "")))]
    ratio = reads.tenant_positive_ratio(evidence_rows)
    post, count = bundle_posterior(evidence_rows, target_id, ratio)
    if post is None or count == 0:
        if mine:
            return {
                "status": "ok",
                "mode": "contradiction_pair",
                "pairs": mine,
                "evidence_count": 0,
                "note": "Contradicting evidence exists. No synthetic posterior.",
            }
        return {
            "status": "not_computable",
            "mode": "stance",
            "reason": "The claim is stance-free and no conflict flag pairs it.",
            "evidence_count": 0,
        }
    if count < min_signals:
        return {
            "status": "insufficient_evidence",
            "mode": "stance",
            "evidence_count": count,
            "min_signals": min_signals,
            "reason": "Fewer stance rows than the weak-supervision floor.",
        }
    return {
        "status": "ok",
        "mode": "stance",
        "p_negative": logic_ops.p_negative(post),
        "interval_low": post.interval_low,
        "interval_high": post.interval_high,
        "evidence_count": count,
        "posterior": post_dict(post, clock_of([target])),
    }


def contradiction(flags: list[Row], statement_id: str | None) -> dict[str, object]:
    """Consume the W3 cascade's unresolved flags. Never re-detect."""
    pairs = flags
    if statement_id:
        pairs = [f for f in flags if statement_id in (str(f.get("a", "")), str(f.get("b", "")))]
    return {
        "status": "ok",
        "pairs": pairs,
        "count": len(pairs),
        "source": "conflicts_scan flags. The cascade is the one detector.",
    }
