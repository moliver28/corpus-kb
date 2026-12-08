"""The degraded-aware route envelope (degraded program W4-4/W4-5).

A degraded route swaps the pinned vector-dependent methods for their
working lexical siblings; the swap's why names the swap in plain
English. The run hint carries the op's required args (question-filled
for query-shaped params, ``<name>`` placeholders otherwise) plus the
method's pinned keyphrase variant, so the plugin's ``op_runner.validate``
accepts the call end-to-end.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast

from corpus_kb.analysis.method_register import MethodRecommendation, MethodRecord
from corpus_kb.analysis.method_register_loader import load_method_register
from corpus_kb.analysis.question_intent import QuestionIntent
from corpus_kb.analysis.question_router import RouteResult, RoutingTrace
from corpus_kb.tools.analysis_route_envelope import build_envelope, build_override_envelope

_QUESTION = "Which phrases best describe what each document says?"
_SWAP_WHY = "The embedding service is down, so the route uses {name} instead."
_PLUGIN_PATH = str(Path(__file__).resolve().parents[1] / "plugins" / "corpus-rag")


def _register() -> Any:
    """The real 33-row register."""
    return load_method_register({})


def _recommendation(record: MethodRecord, reason: str) -> MethodRecommendation:
    """One ranked row over a real register record."""
    return MethodRecommendation(
        **record.model_dump(), rank=1, rank_reason=reason, missing_inputs=[]
    )


def _result(chosen: str, *, degraded: bool = True, ranked_ids: list[str] | None = None):
    """One routing result: chosen first, the router's order kept."""
    register = _register()
    ids = ranked_ids if ranked_ids is not None else [chosen]
    ranked = [
        _recommendation(
            next(row for row in register.methods if row.id == method_id),
            f"Rank reason for {method_id}.",
        )
        for method_id in ids
    ]
    return RouteResult(
        status="resolved",
        degraded=degraded,
        intent=QuestionIntent(
            question=_QUESTION,
            status="resolved",
            confidence=1.0,
            method_id=chosen,
            ranked_method_ids=list(ids),
        ),
        ranked=ranked,
        trace=RoutingTrace(mode="phrase", threshold=0.55, margin=0.1, scores=[]),
    )


def test_degraded_route_swaps_06_to_05() -> None:
    """A dead embed class substitutes the keyphrase sibling, why names it."""
    envelope = build_envelope(_QUESTION, _register(), _result("06"))
    assert envelope["status"] == "degraded"
    rows = cast("list[dict[str, Any]]", envelope["ranked"])
    assert rows[0]["method_id"] == "05"
    assert rows[0]["name"] == "TF-IDF keyphrase scan"
    assert rows[0]["why"] == _SWAP_WHY.format(name="TF-IDF keyphrase scan")
    intent = cast("dict[str, Any]", envelope["intent"])
    assert intent["method_id"] == "05"


def test_degraded_route_swaps_16_to_15() -> None:
    """The frozen-embeddings classifier swaps to the TF-IDF linear row."""
    envelope = build_envelope(_QUESTION, _register(), _result("16"))
    rows = cast("list[dict[str, Any]]", envelope["ranked"])
    assert rows[0]["method_id"] == "15"
    assert rows[0]["name"] == "TF-IDF with logistic regression or linear SVM"
    intent = cast("dict[str, Any]", envelope["intent"])
    assert intent["method_id"] == "15"


def test_live_route_keeps_06_with_its_variant_hint() -> None:
    """No degradation: 06 stays, the hint carries the embedding variant."""
    envelope = build_envelope(_QUESTION, _register(), _result("06", degraded=False))
    rows = cast("list[dict[str, Any]]", envelope["ranked"])
    assert rows[0]["method_id"] == "06"
    assert rows[0]["run_hint"] == {
        "op": "keyphrases_extract",
        "params": {"variant": "embedding"},
    }


def test_search_hint_carries_the_question() -> None:
    """The query-shaped required arg rides with the question as its value."""
    envelope = build_envelope(_QUESTION, _register(), _result("23", degraded=False))
    rows = cast("list[dict[str, Any]]", envelope["ranked"])
    assert rows[0]["run_hint"] == {"op": "search", "params": {"query": _QUESTION}}


def test_override_path_never_substitutes() -> None:
    """An expert override keeps the analyst's method, even degraded."""
    register = _register()
    record = next(row for row in register.methods if row.id == "06")
    envelope = build_override_envelope(_QUESTION, register, _result("06"), record)
    rows = cast("list[dict[str, Any]]", envelope["ranked"])
    assert rows[0]["method_id"] == "06"
    assert rows[0]["why"] == "Set by the analyst."


def test_swap_does_not_duplicate_the_sibling_row() -> None:
    """06 swapped to 05 plus 05 itself: one row, first occurrence wins."""
    envelope = build_envelope(_QUESTION, _register(), _result("06", ranked_ids=["06", "05"]))
    rows = cast("list[dict[str, Any]]", envelope["ranked"])
    ids = [row["method_id"] for row in rows]
    assert ids == ["05"]


def test_op_runner_accepts_the_keyphrase_hints_end_to_end() -> None:
    """The hints' params pass the plugin's validate against the live inventory."""
    if _PLUGIN_PATH not in sys.path:
        sys.path.insert(0, _PLUGIN_PATH)
        added = True
    else:
        added = False  # another module (the plugin's own tests) inserted it
    try:
        import op_runner

        from corpus_kb.cli.cli_operations import build_inventory

        inventory = build_inventory()
        for method_id, expected_variant in (("06", "embedding"), ("07", "llm")):
            envelope = build_envelope(_QUESTION, _register(), _result(method_id, degraded=False))
            rows = cast("list[dict[str, Any]]", envelope["ranked"])
            hint = cast("dict[str, Any]", rows[0]["run_hint"])
            assert hint["op"] == "keyphrases_extract"
            assert hint["params"] == {"variant": expected_variant}
            op_row = op_runner.find_op(inventory, "keyphrases_extract")
            assert op_row is not None
            op_runner.validate(op_row, "keyphrases_extract", hint["params"])
    finally:
        if added:
            sys.path.remove(_PLUGIN_PATH)
