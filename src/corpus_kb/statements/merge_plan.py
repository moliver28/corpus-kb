"""Merge-cluster planning (athena spec op 2) — gates inside one cluster.

Gate 3 for every candidate pair, then the component pass:

  * the locked NLI judge answers ENTAIL both ways before a pair joins
    a merge component (two independent judgments, temp 0);
  * CONTRADICT in either direction marks a competing pair (the
    conflicts-scan detector owns contradictions; this op only reports);
  * one ENTAIL plus one NEUTRAL is a SUBSUMPTION proposal — report
    only, never auto-collapsed;
  * NLI verdicts are NOT transitive: components failing the pairwise
    closure check drop to ``unresolved`` instead of merging on chains.

Representative rule (fixed lexicographic order): confidence DESC,
COALESCE(valid_at, observed_at) ASC, statement_id ASC.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from corpus_kb.analysis.nli_contract import NliError

from .merge_gates import (
    choose_representative,
    closure_ok,
    connected_components,
    pair_compatible,
)

Row = dict[str, Any]
NliFn = Callable[[str, str], Awaitable[str]]

# Pair-judgment budget: an unbounded corpus-wide NLI sweep rides no rails.
NLI_PAIR_BUDGET = 100


def reference(row: Row) -> dict[str, str]:
    return {"statement_id": str(row.get("statement_id", "")), "text": str(row.get("text", ""))}


def _flag(a: Row, b: Row, reason: str, unresolved: list[dict[str, str]]) -> None:
    unresolved.append(
        {"a": str(a.get("statement_id", "")), "b": str(b.get("statement_id", "")), "reason": reason}
    )


def group_record(rep: Row, absorbed: list[Row], rule: str) -> dict[str, object]:
    """One plan group: the surviving row plus its absorbed provenance."""
    via = "identity" if rule == "identity" else "gates"
    return {
        "representative": reference(rep),
        "absorbed": [{**reference(row), "via": via} for row in absorbed],
        "rule": rule,
    }


async def _judge_pair(a: Row, b: Row, nli: NliFn) -> tuple[str, str]:
    """Two locked NLI judgments: (a entails b, b entails a)."""
    first = await nli(str(a.get("text", "")), str(b.get("text", "")))
    second = await nli(str(b.get("text", "")), str(a.get("text", "")))
    return (first, second)


async def _judge_gate(
    a: Row,
    b: Row,
    *,
    nli: NliFn | None,
    budget: dict[str, int],
    unresolved: list[dict[str, str]],
    approved: list[tuple[int, int]],
    approved_set: set[frozenset[int]],
    subsumptions: list[dict[str, object]],
    positions: tuple[int, int],
) -> None:
    """Gate 3 for one pair: the double-ENTAIL judgment plus its reports."""
    if nli is None:
        _flag(a, b, "nli_unavailable", unresolved)
        return
    if budget["judged"] >= NLI_PAIR_BUDGET:
        _flag(a, b, "nli_budget", unresolved)
        return
    try:
        forward, backward = await _judge_pair(a, b, nli)
    except NliError:
        _flag(a, b, "nli_unusable", unresolved)
        return
    budget["judged"] += 1
    if "CONTRADICT" in (forward, backward):
        _flag(a, b, "competing", unresolved)
        return
    if forward == "ENTAIL" and backward == "ENTAIL":
        approved.append(positions)
        approved_set.add(frozenset(positions))
        return
    if forward == "ENTAIL" and backward == "NEUTRAL":
        subsumptions.append({"parent": reference(a), "child": reference(b)})
        return
    if backward == "ENTAIL" and forward == "NEUTRAL":
        subsumptions.append({"parent": reference(b), "child": reference(a)})
        return
    _flag(a, b, "nli_ambiguous", unresolved)


async def plan_cluster(
    members: list[Row],
    conflict_pairs: set[frozenset[str]],
    *,
    nli: NliFn | None,
    budget: dict[str, int],
    groups: list[dict[str, object]],
    subsumptions: list[dict[str, object]],
    unresolved: list[dict[str, str]],
    absorbed_ids: set[str],
) -> None:
    """Gates 1-3 inside one cosine cluster; approved pairs join components."""
    approved_edges: list[tuple[int, int]] = []
    approved_set: set[frozenset[int]] = set()
    for i, a in enumerate(members):
        for j in range(i + 1, len(members)):
            b = members[j]
            pair_ids = frozenset((str(a.get("statement_id")), str(b.get("statement_id"))))
            if pair_ids in conflict_pairs:
                _flag(a, b, "conflict_flag", unresolved)
            elif not pair_compatible(a, b):
                _flag(a, b, "structured_gate", unresolved)
            else:
                await _judge_gate(
                    a,
                    b,
                    nli=nli,
                    budget=budget,
                    unresolved=unresolved,
                    approved=approved_edges,
                    approved_set=approved_set,
                    subsumptions=subsumptions,
                    positions=(i, j),
                )
    for component in connected_components(len(members), approved_edges):
        if len(component) < 2:
            continue
        if not closure_ok(component, approved_set):
            ordered = sorted(component)
            for i in ordered:
                for j in ordered:
                    if i < j and frozenset((i, j)) not in approved_set:
                        _flag(members[i], members[j], "non_transitive", unresolved)
            continue
        rows_component = [members[i] for i in sorted(component)]
        rep = choose_representative(rows_component)
        rest = [row for row in rows_component if row is not rep]
        for row in rest:
            absorbed_ids.add(str(row.get("statement_id", "")))
        groups.append(group_record(rep, rest, "double_entail"))
