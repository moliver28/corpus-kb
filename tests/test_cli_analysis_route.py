"""The analysis-route CLI emit helper: human text mirrors the envelope.

Text mode must surface the ambiguity ladder (method id + why per
reading), so the "re-run with your pick" instruction is followable:
the printed ids are exactly what ``--method-id`` accepts. A decided
answer also prints the chosen method's next questions, verbatim, and
its next-method chain as ``try next`` lines (the ``corpus-kb`` run
command, then the why). The W4-5 end-to-end check rides here too: the
route envelope's run hints pass the plugin's ``op_runner.validate``
against the live inventory for the two keyphrase methods.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast

import pytest

from corpus_kb.analysis.method_register import MethodRecommendation
from corpus_kb.analysis.method_register_loader import load_method_register
from corpus_kb.analysis.question_intent import QuestionIntent
from corpus_kb.analysis.question_router import RouteResult, RoutingTrace
from corpus_kb.cli.cli_analysis_route import _route_emit
from corpus_kb.tools.analysis_route_envelope import build_envelope

_PLUGIN_PATH = str(Path(__file__).resolve().parents[1] / "plugins" / "corpus-rag")
_QUESTION = "Which phrases best describe what each document says?"

_AMBIGUOUS: dict[str, object] = {
    "status": "ambiguous",
    "intent": {"status": "ambiguous", "note": None},
    "ranked": [
        {
            "method_id": "05",
            "name": "Cluster method",
            "why": "How do I cluster my documents by theme?",
            "run_hint": {"op": None, "params": {}},
        }
    ],
    "interpretations": [
        {
            "method_id": "05",
            "method_name": "Cluster method",
            "why": "How do I cluster my documents by theme?",
        },
        {
            "method_id": "01",
            "method_name": "Codebook method",
            "why": "How do I build a codebook for my interviews?",
        },
    ],
    "trace": {"mode": "phrase", "threshold": 0.55, "margin": 0.1, "scores": []},
}


def test_text_mode_lists_the_reading_ids(capsys: pytest.CaptureFixture[str]) -> None:
    """Ambiguous answers print each reading id + why for --method-id."""
    _route_emit(_AMBIGUOUS, json_output=False)
    out = capsys.readouterr().out
    assert "analysis-route: ambiguous" in out
    assert "  readings:" in out
    assert "- 05 (Cluster method)" in out
    assert "- 01 (Codebook method)" in out
    # Ambiguous: no method is chosen, so no next questions and no chain.
    assert "next questions:" not in out
    assert "try next:" not in out


def test_text_mode_resolved_has_no_readings_block(capsys: pytest.CaptureFixture[str]) -> None:
    resolved: dict[str, object] = {
        "status": "resolved",
        "intent": {"status": "resolved", "note": None},
        "ranked": [
            {
                "method_id": "29",
                "name": "Near-duplicate and paraphrase detection",
                "why": "Find duplicate or paraphrased records before analysis.",
                "run_hint": {"op": "duplicates_screen", "params": {}},
            }
        ],
        "interpretations": [],
        "suggestions": [
            "Which near duplicates are genuinely separate speakers?",
            "How do thresholds split review from merge?",
        ],
        "trace": {"mode": "phrase", "threshold": 0.55, "margin": 0.1, "scores": []},
    }
    _route_emit(resolved, json_output=False)
    out = capsys.readouterr().out
    assert "analysis-route: resolved" in out
    assert "method: 29 (Near-duplicate and paraphrase detection)" in out
    assert "readings:" not in out
    # The chosen method's follow-up questions print verbatim.
    assert "  next questions:" in out
    assert "- Which near duplicates are genuinely separate speakers?" in out
    assert "- How do thresholds split review from merge?" in out


def test_text_mode_resolved_without_suggestions_has_no_block(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No ``suggests`` on the chosen row: no next-questions block."""
    resolved: dict[str, object] = {
        "status": "resolved",
        "intent": {"status": "resolved", "note": None},
        "ranked": [
            {
                "method_id": "29",
                "name": "Near-duplicate and paraphrase detection",
                "why": "Find duplicate or paraphrased records before analysis.",
                "run_hint": {"op": "duplicates_screen", "params": {}},
            }
        ],
        "interpretations": [],
        "trace": {"mode": "phrase", "threshold": 0.55, "margin": 0.1, "scores": []},
    }
    _route_emit(resolved, json_output=False)
    out = capsys.readouterr().out
    assert "next questions:" not in out


def test_json_mode_prints_the_envelope_verbatim(capsys: pytest.CaptureFixture[str]) -> None:
    _route_emit(_AMBIGUOUS, json_output=True)
    out = capsys.readouterr().out
    assert '"status": "ambiguous"' in out


_NEXT_METHODS: dict[str, object] = {
    "status": "resolved",
    "intent": {"status": "resolved", "note": None},
    "ranked": [
        {
            "method_id": "04",
            "name": "Label build",
            "why": "How do I build labels for my interviews?",
            "run_hint": {"op": "label_build", "params": {}},
        }
    ],
    "interpretations": [],
    "suggestions": ["Which labels cover speaker turns?"],
    "next_methods": [
        {
            "method_id": "13",
            "title": "Centroid classify",
            "why": "Build on this method with Centroid classify (novice level).",
            "run": "corpus-kb centroids-classify",
        },
        {
            "method_id": "14",
            "title": "Neighbor classify",
            "why": "Build on this method with Neighbor classify (novice level).",
            "run": "corpus-kb neighbors-classify",
        },
    ],
    "trace": {"mode": "phrase", "threshold": 0.55, "margin": 0.1, "scores": []},
}


def test_text_mode_resolved_prints_the_next_method_chain(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A decided answer prints its chain: one run command + why per row."""
    _route_emit(_NEXT_METHODS, json_output=False)
    out = capsys.readouterr().out
    assert "  try next:" in out
    assert (
        "- corpus-kb centroids-classify: Build on this method with "
        "Centroid classify (novice level)." in out
    )
    assert "- corpus-kb neighbors-classify: Build on this method with" in out


def test_text_mode_prints_the_ladder_receipt(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The ladder receipt prints its rows; the fix lines ride along."""
    envelope = dict(_NEXT_METHODS)
    envelope["journey"] = [
        {
            "name": "journey_state",
            "status": "ok",
            "detail": "You have 5 chunks and 5 vectors.",
            "fix": "",
            "doc": "",
        },
        {
            "name": "journey_next",
            "status": "ok",
            "detail": "Next: label chunks with method 15.",
            "fix": "corpus-kb lexical-classify",
            "doc": "",
        },
    ]
    _route_emit(envelope, json_output=False)
    out = capsys.readouterr().out
    assert "  your analysis ladder:" in out
    assert "- journey_state: OK - You have 5 chunks and 5 vectors." in out
    assert "- journey_next: OK - Next: label chunks with method 15." in out
    assert "fix: corpus-kb lexical-classify" in out


def test_text_mode_skipped_ladder_still_prints_one_row(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unreadable build state prints its one honest skipped row."""
    envelope = dict(_NEXT_METHODS)
    envelope["journey"] = [
        {
            "name": "journey",
            "status": "skipped",
            "detail": "The build state could not be read.",
            "fix": "corpus-kb doctor",
            "doc": "",
        },
    ]
    _route_emit(envelope, json_output=False)
    out = capsys.readouterr().out
    assert "your analysis ladder:" in out
    assert "- journey: SKIPPED - The build state could not be read." in out


def test_text_mode_empty_next_methods_prints_no_try_next_block(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Honest empties: an empty chain or a missing key prints no block."""
    _route_emit(dict(_NEXT_METHODS, next_methods=[]), json_output=False)
    assert "try next:" not in capsys.readouterr().out
    _route_emit({"status": "degraded", "next_methods": []}, json_output=False)
    assert "try next:" not in capsys.readouterr().out
    stripped = {key: value for key, value in _NEXT_METHODS.items() if key != "next_methods"}
    _route_emit(stripped, json_output=False)
    assert "try next:" not in capsys.readouterr().out


# ---------------------------------------------------------------------------
# W4-5 end-to-end: the run hints the CLI emits pass the plugin's
# op_runner.validate against the live inventory (the done-when's cited
# evidence lives in this suite).
# ---------------------------------------------------------------------------


def _hint_envelope(method_id: str) -> dict[str, Any]:
    """One live-register envelope: the chosen method, not degraded."""
    register = load_method_register({})
    record = next(row for row in register.methods if row.id == method_id)
    ranked = MethodRecommendation(
        **record.model_dump(),
        rank=1,
        rank_reason=f"Rank reason for {method_id}.",
        missing_inputs=[],
    )
    result = RouteResult(
        status="resolved",
        degraded=False,
        intent=QuestionIntent(
            question=_QUESTION,
            status="resolved",
            confidence=1.0,
            method_id=method_id,
            ranked_method_ids=[method_id],
        ),
        ranked=[ranked],
        trace=RoutingTrace(mode="phrase", threshold=0.55, margin=0.1, scores=[]),
    )
    return cast("dict[str, Any]", build_envelope(_QUESTION, register, result))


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
            rows = cast("list[dict[str, Any]]", _hint_envelope(method_id)["ranked"])
            hint = cast("dict[str, Any]", rows[0]["run_hint"])
            assert hint["op"] == "keyphrases_extract"
            assert hint["params"] == {"variant": expected_variant}
            op_row = op_runner.find_op(inventory, "keyphrases_extract")
            assert op_row is not None
            op_runner.validate(op_row, "keyphrases_extract", hint["params"])
    finally:
        if added:
            sys.path.remove(_PLUGIN_PATH)
