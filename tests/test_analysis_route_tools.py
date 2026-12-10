"""The analysis_route handler: typed gates, envelope grammar, determinism.
The golden check freezes ONE full envelope as JSON (sort_keys) and
byte-compares it: same question, same bytes. The embedder rides module
seams (the pgml provider answers ``None``, the fakes answer fixed
vectors), so no test needs Ollama. The register rides the one loader
seam for the tiny-register rows.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

import pytest

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.analysis.method_register import MethodRegister
from corpus_kb.analysis.method_register_loader import load_method_register
from corpus_kb.analysis.method_register_rubric import rank_methods
from corpus_kb.errors import (
    ERROR_MAP,
    NoMethodMatchesError,
    QuestionTooShortError,
    ValidationError,
)
from corpus_kb.tools import analysis_route_tools
from corpus_kb.tools.analysis_route_tools import analysis_route

# Four authored phrases of method 29: the phrase path scores 4/6 and
# resolves; the envelope keys stay identical in every embedder mode.
QUESTION = (
    "Find duplicate or paraphrased records before analysis. "
    "Which records say nearly the same thing? "
    "I want to merge near duplicates without losing speakers. "
    "Detect repeated submissions and rephrased copies."
)

# The frozen full envelope for the golden query (one line, sort_keys;
# the determinism pin). The pgml config answers phrase mode, and the env
# DSN is pinned empty in the test, so the #432 journey receipt is the
# fixed skipped row on every host. Regenerate by running the golden
# query with CORPUS_KB_DATABASE_URL unset and serializing with
# json.dumps(result, sort_keys=True).
GOLDEN_JSON = """{"intent": {"axes": {"comparison_structure": null, "cost_tier": null, "evidence_basis": null, "output_form": null, "statistical_rigor": null, "task_type": null}, "confidence": 1.0, "method_id": "29", "note": null, "question": "find duplicate or paraphrased records before analysis. which records say nearly the same thing? i want to merge near duplicates without losing speakers. detect repeated submissions and rephrased copies.", "ranked_method_ids": ["29"], "readings": [], "status": "resolved"}, "journey": [{"detail": "The build state could not be read, so the ladder cannot say where you are. Run: corpus-kb doctor.", "doc": "docs/GETTING-STARTED.md", "embedding_dimensions": null, "fix": "corpus-kb doctor", "name": "journey", "status": "skipped"}], "next_methods": [], "ranked": [{"method_id": "29", "name": "Near-duplicate and paraphrase detection", "run_hint": {"op": "duplicates_screen", "params": {}}, "why": "Find duplicate or paraphrased records before analysis."}], "status": "resolved", "suggestions": ["Which near duplicates are genuinely separate speakers?", "How do thresholds split review from merge?", "What paraphrases survived the exact-match pass?"], "trace": {"margin": 0.1, "mode": "phrase", "scores": [{"method_id": "29", "score": 4.0}], "threshold": 0.55}}"""  # noqa: E501


class _FlatEmbedder:
    """Deterministic fake: every text maps to the same unit vector.

    All cosines collapse to 1.0, so multi-candidate questions tie and the
    margin rule answers ambiguous — deterministic, no Ollama.
    """

    def embed(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]


_PGML = {"embedding": {"provider": "pgml"}}

_TIE_A = "How do I cluster my documents by theme?"
_TIE_B = "How do I build a codebook for my interviews?"

# Two filler phrases per id for the six-row fallback-pool fixture: none
# may contain "cluster" (the pool winner's direction) or overlap the
# pool question ("I want a cluster breakdown of my interview notes.").
_FILLER_PHRASES = {
    "01": ("Which first codes anchor the book?", "How do codes split by speaker?"),
    "02": ("What themes recur across the interviews?", "Which quotes carry the theme?"),
    "03": ("How do the topics drift over time?", "Which months shift the topic mix?"),
    "04": ("What errors repeat in the transcripts?", "Which mistakes recur weekly?"),
    "05": ("How do the speakers contradict each other?", "Which pairs disagree most?"),
}


def _record(
    id_: str,
    name: str,
    phrases: list[str] | None = None,
    suggests: list[str] | None = None,
    *,
    op: str | None = None,
    difficulty: str | None = None,
    produces: list[str] | None = None,
    consumes: list[str] | None = None,
    after: list[str] | None = None,
) -> dict[str, object]:
    """One minimal valid method row; ``None`` drops the routing field."""
    status = "implemented_existing" if op is not None else "not_planned"
    row: dict[str, object] = {
        "id": id_,
        "name": name,
        "summary": "A short active summary for the test row.",
        "paradigm": "unsupervised",
        "evidence_label": "model_based",
        "inputs_required": ["raw_text"],
        "calibration_effort": "low",
        "autonomy": "automated_with_audit",
        "complexity_tier": "baseline",
        "selection_priority": "first",
        "selection_notes": "First for the test need.",
        "robustness_caveat": "Results change with the input wording.",
        "bias_risk": "The method can favor common wording.",
        "efficiency_workload": "One pass over the records.",
        "output_family": "scores",
        "output_shape": "One score per record.",
        "usage_guidance": "Use it for quick screening.",
        "validation_required": "Check a sample of the scores.",
        "permitted_claims": "Screening claims only.",
        "do_not_claim": "Do not claim calibrated error rates.",
        "implementation_status": status,
        "op": op,
        "sources": ["https://example.com/method"],
    }
    if phrases is not None:
        row["question_phrases"] = phrases
    if suggests is not None:
        row["suggests"] = suggests
    if difficulty is not None:
        row["difficulty"] = difficulty
    if produces is not None:
        row["produces"] = produces
    if consumes is not None:
        row["consumes"] = consumes
    if after is not None:
        row["after"] = after
    return row


def _register(*rows: dict[str, object]) -> MethodRegister:
    return MethodRegister.model_validate(
        {
            "register_version": "1.1.0",
            "source_document": {"title": "Test document", "path_note": "Test rows only."},
            "selection_rules": ["Match the required output."],
            "adjacent_candidates": "None.",
            "methods": list(rows),
        }
    )


class _ZeroEmbedder:
    """The degraded-embedder signal: every vector is the zero vector."""

    def embed(self, text: str) -> list[float]:
        return [0.0] * 8


class _SplitEmbedder:
    """Cluster-flavored text maps to e1, everything else to e2.

    The cluster centroid and the cluster question share one direction, so
    the embedding path picks a clear winner: status ``resolved`` with no
    degradation. Deterministic, no Ollama.
    """

    def embed(self, text: str) -> list[float]:
        if "cluster" in text.casefold():
            return [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        return [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]


# Method 29's authored next questions, verbatim from the register YAML
# (analysis_methods.yaml). The envelope copies them, never rewords them.
_S29_SUGGESTS = [
    "Which near duplicates are genuinely separate speakers?",
    "How do thresholds split review from merge?",
    "What paraphrases survived the exact-match pass?",
]


async def _run(
    question: object = QUESTION,
    method_id: str | None = None,
    config: dict[str, object] | None = _PGML,
) -> dict[str, object]:
    return await analysis_route(
        cast("asyncpg.Pool", None),  # routing reads no database
        config=config,
        question=cast("str", question),  # the typed gate owns the wrong-type case
        method_id=method_id,
    )


async def test_non_string_question_rejected() -> None:
    with pytest.raises(ValidationError) as excinfo:
        await _run(question=12345)
    assert "question" in str(excinfo.value)
    assert excinfo.value.remediation


@pytest.mark.parametrize("question", ["", "   ", "short", "  abc  ", "7 chars"])
async def test_short_question_rejected(question: str) -> None:
    with pytest.raises(QuestionTooShortError) as excinfo:
        await _run(question=question)
    assert str(excinfo.value) == "Ask a question of at least 8 characters."
    assert excinfo.value.remediation


async def test_exact_minimum_question_accepted() -> None:
    """Eight characters after strip pass the gate (off-by-one freeze)."""
    result = await _run(question="8 chars!")
    assert set(result) >= {"status", "intent", "ranked", "trace"}


async def test_unknown_override_rejected() -> None:
    with pytest.raises(ValidationError) as excinfo:
        await _run(method_id="99")
    assert "method_id" in str(excinfo.value)
    assert excinfo.value.remediation


async def test_phrase_mode_envelope_shape() -> None:
    """No sync embedder (pgml): the fast path resolves undegraded.

    The degraded flag rides envelope status AND ``intent.note`` only
    when the router needed the embedding stage and could not serve it.
    """
    result = await _run()
    assert set(result) == {
        "status",
        "intent",
        "ranked",
        "next_methods",
        "trace",
        "journey",
        "suggestions",
    }
    assert result["next_methods"] == []
    assert result["status"] == "resolved"
    ranked = cast("list[dict[str, object]]", result["ranked"])
    assert len(ranked) == 1
    top = ranked[0]
    assert top["method_id"] == "29"
    assert top["why"] == "Find duplicate or paraphrased records before analysis."
    assert top["run_hint"] == {"op": "duplicates_screen", "params": {}}
    intent = cast("dict[str, object]", result["intent"])
    assert intent["status"] == "resolved"
    assert intent["note"] is None
    assert intent["method_id"] == "29"
    trace = cast("dict[str, object]", result["trace"])
    assert trace["mode"] == "phrase"
    assert trace["threshold"] == 0.55
    assert trace["margin"] == 0.10


async def test_golden_envelope_is_byte_stable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two runs, one frozen envelope: same query, same bytes, same receipt.

    The env DSN is pinned empty, so the #432 receipt is the fixed skipped
    row — deterministic on every host. See test_analysis_route_journey.py
    for the receipt's own shapes.
    """
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    first = json.dumps(await _run(), sort_keys=True)
    second = json.dumps(await _run(), sort_keys=True)
    assert first == second == GOLDEN_JSON


# -- Suggestion presence (routing W4): the chips ride the CHOSEN method.
#    Present iff the intent resolved AND a method is chosen — the override
#    path and the fast-path phrase answer included. Absent on ambiguous:
#    no method is chosen yet, the ladder is the answer.


async def test_degraded_resolved_envelope_carries_the_register_suggestions() -> None:
    """The fast-path phrase answer (resolved, pgml run) suggests.

    CI and no-Ollama hosts take this path; the chips must survive it.
    The strings are method 29's register rows, verbatim.
    """
    result = await _run()
    assert result["status"] == "resolved"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["status"] == "resolved"
    assert intent["method_id"] == "29"
    assert result["suggestions"] == _S29_SUGGESTS


async def test_healthy_resolved_envelope_carries_the_chosen_suggestions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plain resolved answer (embedding mode, no degradation) suggests.

    The winner is method 05; its three authored strings ride verbatim,
    the runner-up's strings never appear.
    """
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _SplitEmbedder())
    cluster_suggests = [
        "Which cluster count fits these interviews?",
        "How stable are the themes across runs?",
        "What do the outliers say about the topics?",
    ]
    register = _register(
        _record(
            "05",
            "Cluster method",
            [_TIE_A, "Which cluster structure fits these records?"],
            suggests=cluster_suggests,
        ),
        _record(
            "01",
            "Codebook method",
            [_TIE_B, "Can a method help me code these transcripts?"],
            suggests=["Which first codes anchor the book?"],
        ),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=_TIE_A, config={})
    assert result["status"] == "resolved"
    assert result["suggestions"] == cluster_suggests


async def test_suggestions_follow_the_chosen_method_not_the_rubric_top(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Score winner and rubric order can disagree: chips follow the score.

    The question phrase-hits a phrase of each row, so both ride the
    candidate set. Both rows share every rubric axis, so the rubric
    sorts 01 first; the embedding scores pick 05. The chips ride 05 —
    the intent's choice — never the rubric-top row.
    """
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _SplitEmbedder())
    cluster_suggests = [
        "Which cluster count fits these interviews?",
        "How stable are the themes across runs?",
    ]
    codebook_suggests = ["Which first codes anchor the book?"]
    register = _register(
        _record(
            "01",
            "Codebook method",
            [_TIE_B, "Can a method help me code these transcripts?"],
            suggests=codebook_suggests,
        ),
        _record(
            "05",
            "Cluster method",
            [_TIE_A, "Which cluster structure fits these records?"],
            suggests=cluster_suggests,
        ),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=f"{_TIE_A} {_TIE_B}", config={})
    assert result["status"] == "resolved"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["method_id"] == "05"
    ranked = cast("list[dict[str, object]]", result["ranked"])
    assert ranked[0]["method_id"] == "01"
    assert result["suggestions"] == cluster_suggests


async def test_suggestions_survive_a_fallback_pool_bigger_than_the_ranked_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The score winner can sit outside the capped ranked list.

    No phrase hits, so the fallback pool is every phrased row (six).
    The rubric sorts by id, so ranked caps out at 01-05; the embedding
    scores pick 06. The chips must still ride 06 — sourced from the
    register, never from the capped list.
    """
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _SplitEmbedder())
    cluster_suggests = [
        "Which cluster count fits these interviews?",
        "How do the near matches split?",
    ]
    register = _register(
        *[
            _record(
                id_,
                f"Filler method {id_}",
                [_FILLER_PHRASES[id_][0], _FILLER_PHRASES[id_][1]],
            )
            for id_ in ("01", "02", "03", "04", "05")
        ],
        _record(
            "06",
            "Cluster method",
            [
                "Which cluster count fits these interviews?",
                "How stable are the themes across runs?",
            ],
            suggests=cluster_suggests,
        ),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question="I want a cluster breakdown of my interview notes.", config={})
    assert result["status"] == "resolved"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["method_id"] == "06"
    ranked_ids = [
        cast("dict[str, object]", row)["method_id"]
        for row in cast("list[dict[str, object]]", result["ranked"])
    ]
    assert ranked_ids == ["01", "02", "03", "04", "05", "06"]
    assert ranked_ids.count("06") == 1
    assert result["suggestions"] == cluster_suggests


async def test_resolved_winner_always_has_a_row_in_ranked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chosen method keeps a ranked row even when the cap drops it.

    No phrase hits, so the fallback pool is every phrased row (six). The
    rubric sorts 01-05 into the capped list; the embedding scores pick
    06. The resolved answer's method can never be absent from ``ranked``:
    the envelope appends its row after the capped five, and the first
    five stay in rubric order. With no phrase hit, the appended why is
    the rubric reason — a name is never a reason.
    """
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _SplitEmbedder())
    register = _register(
        *[
            _record(id_, f"Filler method {id_}", [_FILLER_PHRASES[id_][0], _FILLER_PHRASES[id_][1]])
            for id_ in ("01", "02", "03", "04", "05")
        ],
        _record(
            "06",
            "Cluster method",
            [
                "Which cluster count fits these interviews?",
                "How stable are the themes across runs?",
            ],
        ),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question="I want a cluster breakdown of my interview notes.", config={})
    assert result["status"] == "resolved"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["method_id"] == "06"
    ranked = cast("list[dict[str, object]]", result["ranked"])
    ranked_ids = [str(row["method_id"]) for row in ranked]
    assert ranked_ids == ["01", "02", "03", "04", "05", "06"]
    winner = ranked[-1]
    assert winner["name"] == "Cluster method"
    assert winner["run_hint"] == {"op": None, "params": {}}
    rubric_reason = next(rec for rec in rank_methods(register) if rec.id == "06").rank_reason
    assert winner["why"] == rubric_reason


async def test_winner_row_why_carries_the_matched_phrase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An appended winner states its matched phrase, like the top row.

    The question contains one authored phrase of every row, so all six
    ride the candidate set as hits. The embedding scores pick 06 (its
    only phrase is the cluster-flavored one); the rubric cap drops it.
    The appended row's why is the phrase 06 matched, verbatim.
    """
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _SplitEmbedder())
    winner_phrase = "Which cluster count fits these interviews?"
    register = _register(
        *[
            _record(id_, f"Filler method {id_}", [_FILLER_PHRASES[id_][0]])
            for id_ in ("01", "02", "03", "04", "05")
        ],
        _record("06", "Cluster method", [winner_phrase]),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    question = " ".join([_FILLER_PHRASES[id_][0] for id_ in ("01", "02", "03", "04", "05")])
    question = f"{question} {winner_phrase}"
    result = await _run(question=question, config={})
    assert result["status"] == "resolved"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["method_id"] == "06"
    ranked = cast("list[dict[str, object]]", result["ranked"])
    ranked_ids = [str(row["method_id"]) for row in ranked]
    assert ranked_ids[:5] == ["01", "02", "03", "04", "05"]
    assert ranked_ids[-1] == "06"
    assert ranked[-1]["why"] == winner_phrase


async def test_ambiguous_envelope_omits_suggestions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ambiguous: no method is chosen yet, so no chips — even when every
    candidate row authors suggestions. The ladder is the answer."""
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _FlatEmbedder())
    register = _register(
        _record(
            "05",
            "Cluster method",
            [_TIE_A, "Which cluster structure fits these records?"],
            suggests=["Which cluster count fits these interviews?"],
        ),
        _record(
            "01",
            "Codebook method",
            [_TIE_B, "Can a method help me code these transcripts?"],
            suggests=["Which first codes anchor the book?"],
        ),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=f"{_TIE_A} {_TIE_B}", config={})
    assert result["status"] == "ambiguous"
    assert "interpretations" in result
    assert "suggestions" not in result


async def test_degraded_ambiguous_envelope_omits_suggestions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Degraded + ambiguous: the ladder stays, the chips stay absent.

    Degradation keeps a complete answer's chips (the resolved case), but
    an ambiguous answer never had a chosen method to suggest from.
    """
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _ZeroEmbedder())
    register = _register(
        _record(
            "05",
            "Cluster method",
            [_TIE_A, "Which cluster structure fits these records?"],
            suggests=["Which cluster count fits these interviews?"],
        ),
        _record(
            "01",
            "Codebook method",
            [_TIE_B, "Can a method help me code these transcripts?"],
            suggests=["Which first codes anchor the book?"],
        ),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=f"{_TIE_A} {_TIE_B}")
    assert result["status"] == "degraded"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["status"] == "ambiguous"
    assert "interpretations" in result
    assert "suggestions" not in result


async def test_override_carries_the_override_records_suggestions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The override answer suggests from the OVERRIDE record, verbatim.

    The automatic race here is ambiguous (flat cosine), yet the analyst's
    choice decides — so the chips ride the chosen row.
    """
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _FlatEmbedder())
    codebook_suggests = [
        "Which first codes anchor the book?",
        "How do the codes split by speaker?",
        "When do two codes merge into one?",
    ]
    register = _register(
        _record(
            "05",
            "Cluster method",
            [_TIE_A, "Which cluster structure fits these records?"],
            suggests=["Which cluster count fits these interviews?"],
        ),
        _record(
            "01",
            "Codebook method",
            [_TIE_B, "Can a method help me code these transcripts?"],
            suggests=codebook_suggests,
        ),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=f"{_TIE_A} {_TIE_B}", method_id="01")
    assert result["status"] == "resolved"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["note"] == "expert_override"
    assert result["suggestions"] == codebook_suggests


async def test_no_suggests_omits_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A chosen row with no ``suggests`` omits the key — never an empty list.

    The register schema caps ``suggests`` at one to three strings
    (test_suggests_reject_count_and_word_cap), so the handler's three-row
    cap is defensive only and no four-string fixture can exist here.
    """
    register = _register(_record("05", "Quiet method", [_TIE_A]))
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=_TIE_A)
    intent = cast("dict[str, object]", result["intent"])
    assert intent["status"] == "resolved"
    assert "suggestions" not in result


async def test_ambiguous_envelope_lists_interpretations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tied cosine race answers ambiguous with the top readings.

    The flat fake keeps every cosine at 1.0, so the envelope status is a
    true ``ambiguous`` (not degraded) — the ladder grammar case.
    """
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _FlatEmbedder())
    register = _register(
        _record("05", "Cluster method", [_TIE_A, "Which cluster structure fits these records?"]),
        _record("01", "Codebook method", [_TIE_B, "Can a method help me code these transcripts?"]),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=f"{_TIE_A} {_TIE_B}", config={})
    assert result["status"] == "ambiguous"
    assert set(result) == {
        "status",
        "intent",
        "ranked",
        "next_methods",
        "trace",
        "journey",
        "interpretations",
    }
    assert result["next_methods"] == []
    readings = cast("list[dict[str, object]]", result["interpretations"])
    assert len(readings) == 2
    assert {str(row["method_id"]) for row in readings} == {"01", "05"}
    ranked = cast("list[dict[str, object]]", result["ranked"])
    assert len(ranked) == 2


async def test_degraded_ambiguity_keys_off_the_intent_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Degraded + ambiguous: envelope status degraded, interpretations stay."""
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _ZeroEmbedder())
    register = _register(
        _record("05", "Cluster method", [_TIE_A, "Which cluster structure fits these records?"]),
        _record("01", "Codebook method", [_TIE_B, "Can a method help me code these transcripts?"]),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=f"{_TIE_A} {_TIE_B}")
    assert result["status"] == "degraded"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["note"] == "degraded"
    assert intent["status"] == "ambiguous"
    assert "interpretations" in result


async def test_insufficient_raises_no_method_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register = _register(_record("05", "Phrase-less method"))
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    with pytest.raises(NoMethodMatchesError) as excinfo:
        await _run(question="Is there any method that could help me here?")
    assert str(excinfo.value) == "No analysis method matches the question. Try other words."
    assert excinfo.value.remediation


async def test_override_forces_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    register = _register(
        _record("05", "Cluster method", [_TIE_A, "Which cluster structure fits these records?"]),
        _record("01", "Codebook method", [_TIE_B, "Can a method help me code these transcripts?"]),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question=f"{_TIE_A} {_TIE_B}", method_id="01")
    assert result["status"] == "resolved"
    assert set(result) == {"status", "intent", "ranked", "next_methods", "trace", "journey"}
    assert result["next_methods"] == []
    intent = cast("dict[str, object]", result["intent"])
    assert intent["note"] == "expert_override"
    assert intent["method_id"] == "01"
    assert intent["confidence"] == 0.0
    ranked = cast("list[dict[str, object]]", result["ranked"])
    assert ranked[0]["method_id"] == "01"
    assert ranked[0]["why"] == "Set by the analyst."
    assert ranked[1]["method_id"] == "05"
    assert "interpretations" not in result


async def test_override_works_on_a_phraseless_register(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register = _register(_record("05", "Phrase-less method"))
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    result = await _run(question="Is there any method that could help me here?", method_id="05")
    assert result["status"] == "resolved"
    intent = cast("dict[str, object]", result["intent"])
    assert intent["method_id"] == "05"


async def test_repeat_run_is_byte_identical_with_a_fake_embedder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(analysis_route_tools, "_router_embedder", lambda _cfg: _FlatEmbedder())
    register = _register(
        _record("05", "Cluster method", [_TIE_A, "Which cluster structure fits these records?"]),
        _record("01", "Codebook method", [_TIE_B, "Can a method help me code these transcripts?"]),
    )
    monkeypatch.setattr(analysis_route_tools, "load_method_register", lambda _cfg: register)
    first = json.dumps(await _run(question=f"{_TIE_A} {_TIE_B}", config={}), sort_keys=True)
    second = json.dumps(await _run(question=f"{_TIE_A} {_TIE_B}", config={}), sort_keys=True)
    assert first == second


async def test_pgml_provider_takes_the_phrase_path() -> None:
    """No sync embedder for pgml today: the trace says phrase, never a lie."""
    result = await _run(config=_PGML)
    trace = cast("dict[str, object]", result["trace"])
    assert trace["mode"] == "phrase"


# -- Adapter config flow (fix round 3): the routing knobs must reach the
#    handler on EVERY surface, not only MCP and the CLI. The pgml provider
#    keeps the phrase path, so the stacked QUESTION scores 4.0 (four
#    unique seeded phrases, idf-weighted): a 4.5 threshold must flip the
#    intent to ambiguous, a 0.2 threshold must leave it resolved.
#    monkeypatched load_config = startup config.


async def _http_route_with_config(
    monkeypatch: pytest.MonkeyPatch, threshold: float
) -> dict[str, object]:
    from starlette.testclient import TestClient

    import corpus_kb.api.research_http as research_http
    import corpus_kb.config as config_module
    from corpus_kb.api.http import create_http_app

    monkeypatch.setattr(
        config_module,
        "load_config",
        lambda: _threshold_config(threshold),
    )
    research_http.set_research_pool(object())  # identity-only; reads no data
    try:
        client = TestClient(create_http_app())
        response = client.post("/api/analysis/route", json={"question": QUESTION})
        assert response.status_code == 200, response.text
        envelope: dict[str, object] = response.json()
        return envelope
    finally:
        research_http.set_research_pool(None)


def _threshold_config(threshold: float) -> dict[str, object]:
    return {
        "embedding": {"provider": "pgml"},
        "analysis": {"routing": {"confidence_threshold": threshold}},
    }


async def test_http_adapter_passes_the_routing_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope = await _http_route_with_config(monkeypatch, 4.5)
    intent = cast("dict[str, object]", envelope["intent"])
    assert intent["status"] == "ambiguous"


async def test_http_adapter_default_threshold_resolves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope = await _http_route_with_config(monkeypatch, 0.2)
    intent = cast("dict[str, object]", envelope["intent"])
    assert intent["status"] == "resolved"


async def test_socket_adapter_passes_the_routing_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import corpus_kb.api.research_http as research_http
    import corpus_kb.config as config_module
    from corpus_kb.api.socket import JSONRPCServer

    monkeypatch.setattr(
        config_module,
        "load_config",
        lambda: _threshold_config(4.5),
    )
    research_http.set_research_pool(object())
    try:
        server = JSONRPCServer()
        rpc = await server._process_request(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "analysis_route",
                    "params": {"question": QUESTION},
                }
            )
        )
    finally:
        research_http.set_research_pool(None)
    assert "result" in rpc, rpc
    intent = cast("dict[str, object]", rpc["result"]["intent"])
    assert intent["status"] == "ambiguous"


def test_rank_reason_never_masquerades_as_a_name() -> None:
    """No phrase hit: the top why is the rubric reason, not the name."""
    register = load_method_register({})
    top = rank_methods(register)[0]
    assert top.rank_reason != top.name


async def test_error_triples_match_the_error_map() -> None:
    assert ERROR_MAP["question_too_short"] == (400, -32602, 1)
    assert ERROR_MAP["no_method_matches"] == (400, -32602, 1)
    assert QuestionTooShortError.error_type == "question_too_short"
    assert NoMethodMatchesError.error_type == "no_method_matches"
    assert (QuestionTooShortError.http_status, QuestionTooShortError.socket_code) == (400, -32602)
    assert (NoMethodMatchesError.http_status, NoMethodMatchesError.socket_code) == (400, -32602)
