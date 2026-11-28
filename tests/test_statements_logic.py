"""Claim-logic tests: pooled Beta, negation floor, unsound disjunction.

Differential anchor: the conjunction posterior must equal a
hand-computed ``math_core.posterior`` over the same evidence union
(the validation plan's exactness test). The judge is canned; reads are
monkeypatched at the ``logic_reads`` seam. No model, no database.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from corpus_kb.beliefs.math_core import Evidence
from corpus_kb.beliefs.math_core import posterior as exact_posterior
from corpus_kb.errors import ValidationError
from corpus_kb.statements import logic as logic_module
from corpus_kb.statements import logic_ops
from corpus_kb.statements import logic_reads as reads
from corpus_kb.statements.logic import build_logic
from corpus_kb.statements.logic_operators import (
    clock_of,
    conjunction,
    contradiction,
    disjunction,
    negation,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _row(
    sid: str,
    text: str,
    *,
    confidence: float = 0.9,
    offset_seconds: int = 0,
    valid_at: datetime | None = None,
    template_id: str = "preference",
    hash_value: str | None = None,
) -> dict[str, Any]:
    return {
        "statement_id": sid,
        "document_id": f"doc-{sid}",
        "statement_hash": hash_value or f"hash-{sid}",
        "text": text,
        "template_id": template_id,
        "confidence": confidence,
        "valid_at": valid_at,
        "observed_at": T0 + timedelta(seconds=offset_seconds),
        "entities": [],
        "entity_names": ["alice", "ice cream"],
        "conflicted": False,
    }


def _evidence_rows(count: int, negative: bool = False) -> list[dict[str, Any]]:
    word = "dislikes" if negative else "likes"
    return [
        _row(f"e{i}", f"alice {word} ice cream.", offset_seconds=i, confidence=0.8)
        for i in range(count)
    ]


def test_instants_overlap_rule() -> None:
    a = _row("a", "x")
    b = _row("b", "y", offset_seconds=1)
    assert logic_ops.instants_overlap(a, b) is True
    far = _row("c", "z", offset_seconds=5)
    assert logic_ops.instants_overlap(a, far) is False
    naive = _row("d", "w")
    naive["observed_at"] = naive["observed_at"].replace(tzinfo=None)
    assert logic_ops.instants_overlap(a, naive) is True


def test_conjunction_pool_matches_math_core() -> None:
    a = _row("a", "alice likes ice cream.", confidence=0.9, offset_seconds=0)
    b = _row("b", "alice prefers ice cream.", confidence=0.8, offset_seconds=1)
    evidence_rows = [a, b]
    result = conjunction(a, b, evidence_rows)
    assert result["status"] == "ok"
    clock = clock_of([a, b])
    items = [
        Evidence(stance="positive", weight=0.9, observed_at=a["observed_at"]),
        Evidence(stance="positive", weight=0.8, observed_at=b["observed_at"]),
    ]
    expected = exact_posterior(items, now=clock, tenant_positive_ratio=1.0)
    post = result["posterior"]
    assert post["alpha"] == expected.alpha
    assert post["beta"] == expected.beta
    assert post["mean"] == expected.mean
    assert post["clock"] == clock.isoformat()


def test_conjunction_dedups_shared_evidence() -> None:
    a = _row("a", "alice likes ice cream.")
    pooled = logic_ops.pooled_posterior([a, a], None, clock_of([a]))
    single = logic_ops.pooled_posterior([a], None, clock_of([a]))
    assert pooled is not None and single is not None
    assert pooled.alpha == single.alpha
    assert pooled.evidence_count == 1


def test_conjunction_across_disjoint_instants_is_unsound() -> None:
    a = _row("a", "alice likes ice cream.", offset_seconds=0)
    b = _row("b", "alice likes ice cream.", offset_seconds=600)
    result = conjunction(a, b, [a, b])
    assert result["status"] == "unsound"
    assert "revision" in str(result["reason"])


def test_conjunction_without_stance_is_not_computable() -> None:
    a = _row("a", "A plain sentence.")
    b = _row("b", "Another plain sentence.", hash_value="h2")
    result = conjunction(a, b, [a, b])
    assert result["status"] == "not_computable"


def test_negation_floor_and_p_negative() -> None:
    target = _evidence_rows(3)[0]
    evidence = _evidence_rows(3)
    flags: list[dict[str, Any]] = []
    result = negation(target, evidence, flags, min_signals=3)
    assert result["status"] == "ok"
    from corpus_kb.beliefs.rebuild import build_evidence

    bundles = build_evidence(evidence)
    items = [ev for ev, _sid in bundles[0].items]
    post = exact_posterior(items, now=clock_of([target]), tenant_positive_ratio=1.0)
    raw = post.beta / (post.alpha + post.beta)
    assert abs(result["p_negative"] - raw) < 1e-6
    thin = negation(target, evidence[:2], flags, min_signals=3)
    assert thin["status"] == "insufficient_evidence"
    assert thin["evidence_count"] == 2


def test_negation_non_stance_uses_conflict_flags() -> None:
    target = _row("t", "A plain factual sentence.", template_id="statement")
    evidence = [target]
    result = negation(target, evidence, [], min_signals=3)
    assert result["status"] == "not_computable"
    flagged = [{"a": "t", "b": "other", "reason": "x"}]
    paired = negation(target, evidence, flagged, min_signals=3)
    assert paired["status"] == "ok"
    assert paired["mode"] == "contradiction_pair"
    assert paired["pairs"] == flagged


def test_disjunction_is_report_only_and_unsound() -> None:
    a = _row("a", "alice likes ice cream.")
    b = _row("b", "alice prefers ice cream.", hash_value="h2")
    evidence = [a, b, *_evidence_rows(4)]
    result = disjunction(a, b, evidence)
    assert result["unsound"] is True
    assert result["components"]["a"]["posterior"] is not None
    assert "posterior" not in result


def test_co_occurrence_floor_and_posterior() -> None:
    assert logic_ops.co_occurrence_posterior(9, 5) is None
    post = logic_ops.co_occurrence_posterior(12, 8)
    assert post is not None
    assert post.alpha == 11.0
    assert post.beta == 7.0
    assert post.evidence_count == 12


def test_uplevel_ranking_floor_and_cap() -> None:
    rows = [_row(f"c{i:02d}", f"text {i}") for i in range(30)]
    base = logic_ops.cosine([1.0], [1.0])
    vectors = {row["statement_id"]: [base] for row in rows}
    picked = logic_ops.rank_uplevel_candidates(rows, vectors, [base])
    assert len(picked) == logic_ops.UPLEVEL_CANDIDATE_CAP
    assert picked == list(range(logic_ops.UPLEVEL_CANDIDATE_CAP))
    none = logic_ops.rank_uplevel_candidates(rows, {}, [base])
    assert none == []


def test_contradiction_consumes_flags() -> None:
    flags = [{"a": "t", "b": "o", "verdict": "conflict"}]
    result = contradiction(flags, None)
    assert result["count"] == 1
    mine = contradiction(flags, "t")
    assert mine["count"] == 1
    other = contradiction(flags, "zz")
    assert other["count"] == 0


async def test_unknown_operator_fails_typed() -> None:
    with pytest.raises(ValidationError) as excinfo:
        await build_logic(
            None,
            "tenant",
            operator="blend",
            statement_a_id=None,
            statement_b_id=None,
            judge=None,
            embed_fn=None,
        )
    assert "Unknown operator" in str(excinfo.value)
    assert "conjunction" in excinfo.value.remediation


async def test_contradiction_dispatch_reads_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_flags(pool: Any, tenant_id: str, statement_id: str | None = None):
        return [{"a": "t", "b": "o", "verdict": "conflict"}]

    monkeypatch.setattr(reads, "fetch_unresolved_flags", fake_flags)
    envelope = await build_logic(
        object(),
        "tenant",
        operator="contradiction",
        statement_a_id=None,
        statement_b_id=None,
        judge=None,
        embed_fn=None,
    )
    assert envelope["status"] == "success"
    assert envelope["operator"] == "contradiction"
    assert envelope["result"]["count"] == 1
    assert "not written" in envelope["note"]


async def test_entailment_reports_verdict_word_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_docs(pool: Any, tenant_id: str, statement_hash: str) -> list[str]:
        if statement_hash == "hash-a":
            return [f"doc-{i}" for i in range(12)]
        return [f"doc-{i}" for i in range(8)]

    async def judge(premise: str, hypothesis: str) -> str:
        return "ENTAIL"

    monkeypatch.setattr(reads, "fetch_documents_for_hash", fake_docs)
    a = _row("a", "alpha", hash_value="hash-a")
    b = _row("b", "beta", hash_value="hash-b")
    from corpus_kb.statements.logic_operators import entailment

    result = await entailment(object(), "tenant", a, b, judge)
    assert result["nli_verdict"] == "ENTAIL"
    assert result["nli_scores_uncalibrated"] is True
    support = result["co_occurrence"]
    assert support["status"] == "ok"
    assert support["documents_with_both"] == 8
    assert support["posterior"]["alpha"] == 11.0


async def test_negation_dispatch_pinned_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence = _evidence_rows(3)

    async def fake_scan(pool: Any, tenant_id: str) -> list[dict[str, Any]]:
        return evidence

    async def fake_flags(pool: Any, tenant_id: str, statement_id: str | None = None):
        return []

    async def fake_statement(pool: Any, tenant_id: str, statement_id: str) -> dict[str, Any] | None:
        return evidence[0]

    monkeypatch.setattr(logic_module.reads, "fetch_evidence_rows", fake_scan)
    monkeypatch.setattr(logic_module.reads, "fetch_unresolved_flags", fake_flags)
    monkeypatch.setattr(logic_module.reads, "fetch_statement", fake_statement)
    envelope = await build_logic(
        object(),
        "tenant",
        operator="negation",
        statement_a_id="e0",
        statement_b_id=None,
        judge=None,
        embed_fn=None,
        min_signals=3,
    )
    assert envelope["result"]["status"] == "ok"
    assert envelope["result"]["p_negative"] < 0.2
