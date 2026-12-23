"""Claim-merge tests: gates, representative rule, dry-run refusal.

The fixture vectors are sha256 one-hot over 1024 dims; gate tests pass
identical vectors explicitly to force clustering, then assert the
structured gate and judge outcomes. The NLI judge is a canned async
callable — no model call anywhere. Write mode must refuse with the
typed validation error naming the live-set blocker (AM-08).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest

from corpus_kb.errors import ValidationError
from corpus_kb.statements import merge_plan
from corpus_kb.statements.merge import build_merge_plan
from corpus_kb.statements.merge_gates import (
    choose_representative,
    closure_ok,
    connected_components,
    pair_compatible,
    quantities,
)

DIM = 1024


def _vec(text: str) -> list[float]:
    index = int(hashlib.sha256(text.encode()).hexdigest(), 16) % DIM
    vector = [0.0] * DIM
    vector[index] = 1.0
    return vector


def _row(
    sid: str,
    text: str,
    *,
    template_id: str = "opinion",
    confidence: float = 0.5,
    valid_at: datetime | None = None,
    hash_value: str | None = None,
) -> dict[str, Any]:
    preimage = f"{template_id}|{text}"
    return {
        "statement_id": sid,
        "document_id": f"doc-{sid}",
        "statement_hash": hash_value or hashlib.sha256(preimage.encode()).hexdigest(),
        "text": text,
        "template_id": template_id,
        "confidence": confidence,
        "valid_at": valid_at,
        "observed_at": datetime(2026, 1, 1, tzinfo=UTC),
        "entities": [],
    }


def _same_vec(sid: str, text: str) -> list[float]:
    return _vec(text)


def _nli(table: dict[tuple[str, str], str]) -> Any:
    async def judge(premise: str, hypothesis: str) -> str:
        return table[(premise, hypothesis)]

    return judge


def test_quantities_normalization() -> None:
    assert quantities("About 20 percent like it.") == ["20%"]
    assert quantities("about 50 percent") != quantities("about 20 percent")


def test_stance_and_entity_gates() -> None:
    a = _row("a", "I like ice cream.", template_id="preference")
    b = _row("b", "I dislike ice cream.", template_id="preference")
    assert pair_compatible(a, b) is False
    c = _row("c", "I really like ice cream.", template_id="preference")
    assert pair_compatible(a, c) is True
    d = _row("d", "Elena works at Acme.", template_id="fact_triple", hash_value="x4")
    e = _row("e", "Elena works at Beta.", template_id="fact_triple", hash_value="x5")
    d["entities"] = [{"name": "Elena"}, {"name": "Acme"}]
    e["entities"] = [{"name": "Elena"}, {"name": "Beta"}]
    assert pair_compatible(d, e) is False
    assert pair_compatible(d, _row("f", "I like ice cream.", template_id="numeric_claim")) is False


def test_numeric_gate_blocks_different_quantities() -> None:
    a = _row("a", "About 20 percent like it.", template_id="numeric_claim")
    b = _row("b", "About 50 percent like it.", template_id="numeric_claim")
    assert pair_compatible(a, b) is False
    c = _row("c", "About 20 percent like it.", template_id="numeric_claim", hash_value="x9")
    assert pair_compatible(a, c) is True


def test_representative_rule_order() -> None:
    low = _row("a", "same", confidence=0.4, valid_at=datetime(2020, 1, 1, tzinfo=UTC))
    high = _row("b", "same", confidence=0.9, valid_at=datetime(2026, 1, 1, tzinfo=UTC))
    assert choose_representative([low, high]) is high
    tie_old = _row("a", "same", confidence=0.9, valid_at=datetime(2020, 1, 1, tzinfo=UTC))
    tie_new = _row("b", "same", confidence=0.9, valid_at=datetime(2026, 1, 1, tzinfo=UTC))
    assert choose_representative([tie_new, tie_old]) is tie_old
    tie_a = _row("aaa", "same", confidence=0.9)
    tie_b = _row("bbb", "same", confidence=0.9)
    assert choose_representative([tie_b, tie_a]) is tie_a


def test_components_and_closure() -> None:
    components = connected_components(3, [(0, 1), (1, 2)])
    assert components == [{0, 1, 2}]
    approved = {frozenset((0, 1)), frozenset((1, 2))}
    assert closure_ok({0, 1}, approved) is True
    assert closure_ok({0, 1, 2}, approved) is False


async def test_identity_group_merges_without_judge() -> None:
    shared = "x" * 64
    a = _row("a", "I like it.", confidence=0.9, hash_value=shared)
    b = _row("b", "I like it.", confidence=0.4, hash_value=shared)
    plan = await build_merge_plan([a, b], {}, set(), tau_dup=0.85, nli=None)
    assert plan["n_groups"] == 1 and plan["n_absorbed"] == 1
    group = plan["groups"][0]
    assert group["rule"] == "identity"
    assert group["representative"]["statement_id"] == "a"


async def test_conflict_flag_blocks_even_identity() -> None:
    shared = "x" * 64
    a = _row("a", "I like it.", hash_value=shared)
    b = _row("b", "I like it.", hash_value=shared)
    plan = await build_merge_plan([a, b], {}, {frozenset(("a", "b"))}, tau_dup=0.85, nli=None)
    assert plan["n_groups"] == 0
    assert plan["unresolved"][0]["reason"] == "conflict_flag"


async def test_double_entail_merges() -> None:
    a = _row("a", "I quite like ice cream.")
    b = _row("b", "I really like ice cream.")
    judge = _nli({(a["text"], b["text"]): "ENTAIL", (b["text"], a["text"]): "ENTAIL"})
    vectors = {"a": _same_vec("a", a["text"]), "b": _vec("shared-cluster")}
    vectors["b"] = vectors["a"]  # force one cluster
    plan = await build_merge_plan([a, b], vectors, set(), tau_dup=0.85, nli=judge)
    assert plan["n_groups"] == 1 and plan["groups"][0]["rule"] == "double_entail"
    assert plan["subsumptions"] == []


async def test_one_way_entail_is_subsumption_only() -> None:
    a = _row("a", "I quite like ice cream.")
    b = _row("b", "I really like ice cream.")
    judge = _nli({(a["text"], b["text"]): "ENTAIL", (b["text"], a["text"]): "NEUTRAL"})
    vectors = {"a": _vec(str(a["text"])), "b": _vec(str(a["text"]))}
    plan = await build_merge_plan([a, b], vectors, set(), tau_dup=0.85, nli=judge)
    assert plan["n_groups"] == 0
    assert plan["subsumptions"][0]["parent"]["statement_id"] == "a"


async def test_competing_pair_reports_conflicts_scan() -> None:
    a = _row("a", "I quite like ice cream.")
    b = _row("b", "I really like ice cream.")
    judge = _nli({(a["text"], b["text"]): "CONTRADICT", (b["text"], a["text"]): "ENTAIL"})
    vectors = {"a": _same_vec("a", a["text"]), "b": _vec(str(a["text"]))}
    plan = await build_merge_plan([a, b], vectors, set(), tau_dup=0.85, nli=judge)
    assert plan["unresolved"][0]["reason"] == "competing"
    assert "conflicts-scan" in str(plan["note"])


async def test_non_transitive_component_drops() -> None:
    a = _row("a", "alpha claim")
    b = _row("b", "beta claim")
    c = _row("c", "gamma claim")
    shared = _vec("one-cluster")
    vectors = {sid: list(shared) for sid in ("a", "b", "c")}
    judge = _nli(
        {
            (a["text"], b["text"]): "ENTAIL",
            (b["text"], a["text"]): "ENTAIL",
            (b["text"], c["text"]): "ENTAIL",
            (c["text"], b["text"]): "ENTAIL",
            (a["text"], c["text"]): "NEUTRAL",
            (c["text"], a["text"]): "NEUTRAL",
        }
    )
    plan = await build_merge_plan([a, b, c], vectors, set(), tau_dup=0.85, nli=judge)
    assert plan["n_groups"] == 0
    reasons = {u["reason"] for u in plan["unresolved"]}
    assert "non_transitive" in reasons


async def test_missing_judge_marks_unavailable() -> None:
    a = _row("a", "one text")
    b = _row("b", "another text")
    vectors = {"a": _same_vec("a", a["text"]), "b": _vec(str(a["text"]))}
    plan = await build_merge_plan([a, b], vectors, set(), tau_dup=0.85, nli=None)
    assert plan["unresolved"][0]["reason"] == "nli_unavailable"
    assert "judge was unavailable" in str(plan["note"])


async def test_nli_budget_stops_judgments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_plan, "NLI_PAIR_BUDGET", 1)
    rows = [
        _row("a", "text one", hash_value="h1"),
        _row("b", "text one", hash_value="h2"),
        _row("c", "text one", hash_value="h3"),
    ]
    shared = _vec("same vec")
    vectors = {sid: list(shared) for sid in ("a", "b", "c")}

    calls: list[tuple[str, str]] = []

    async def judge(premise: str, hypothesis: str) -> str:
        calls.append((premise, hypothesis))
        return "ENTAIL"

    plan = await build_merge_plan(rows, vectors, set(), tau_dup=0.85, nli=judge)
    assert len(calls) == 2  # one pair judged (two directions), then budget
    assert any(u["reason"] == "nli_budget" for u in plan["unresolved"])


async def test_plans_are_deterministic() -> None:
    shared = "x" * 64
    rows = [_row("a", "same", hash_value=shared), _row("b", "same", hash_value=shared)]
    first = await build_merge_plan(rows, {}, set(), tau_dup=0.85, nli=None)
    second = await build_merge_plan(list(reversed(rows)), {}, set(), tau_dup=0.85, nli=None)
    assert first == second


async def test_write_mode_is_refused_with_blockers() -> None:
    from corpus_kb.tools.statements_tools import statements_merge

    with pytest.raises(ValidationError) as excinfo:
        await statements_merge(None, config={}, write=True)
    message = str(excinfo.value)
    assert "AM-08" in message and "#635" in message
    assert "AM-10" not in message and "#636" not in message
    assert "not shipped" in message


async def test_empty_corpus_is_empty_plan() -> None:
    plan = await build_merge_plan([], {}, set(), tau_dup=0.85, nli=None)
    assert plan == {
        "status": "success",
        "groups": [],
        "subsumptions": [],
        "unresolved": [],
        "n_atoms": 0,
        "n_groups": 0,
        "n_absorbed": 0,
        "reduction_ratio": 0.0,
        "note": plan["note"],
    }
