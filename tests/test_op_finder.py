"""The op finder behind the ``guide`` op: golden bench and phrase-table integrity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from corpus_kb.contracts import OPERATIONS
from corpus_kb.registry.op_finder import (
    DEFAULT_K,
    GUIDE_OUTCOMES,
    MAX_K,
    NEXT_STEP,
    find_operations,
    goal_tokens,
    guide_status,
)
from corpus_kb.registry.op_phrases import OP_PHRASES

GOLDEN = Path(__file__).parent / "fixtures" / "guide_golden.jsonl"


def _rows() -> list[dict[str, object]]:
    lines = GOLDEN.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_every_golden_goal_lands_its_operation_first():
    """Each pinned goal gets its status, and a resolved goal puts the right op on top."""
    failures: list[str] = []
    for row in _rows():
        question = str(row["question"])
        expect = [str(op) for op in row["expect"]]
        status = str(row.get("status") or "resolved")
        matches = find_operations(question)
        names = [match.op.name for match in matches]
        if guide_status(matches) != status:
            failures.append(f"{question!r}: status {guide_status(matches)} != {status} ({names})")
        elif status == "resolved" and names[0] not in expect:
            failures.append(f"{question!r}: top {names[0]} not in {expect} ({names})")
        elif status != "resolved" and not set(expect) <= set(names):
            failures.append(f"{question!r}: {expect} not all listed ({names})")
    assert failures == []


def test_the_bench_covers_both_voices_and_every_outcome():
    rows = _rows()
    kinds = {str(row["kind"]) for row in rows}
    statuses = {str(row.get("status") or "resolved") for row in rows}
    assert {"novice", "cover"} <= kinds
    assert set(statuses) <= set(GUIDE_OUTCOMES)
    assert {"resolved", "ambiguous"} <= statuses


def test_the_phrase_table_names_every_operation_and_nothing_else():
    catalogue = {op.name for op in OPERATIONS}
    assert set(OP_PHRASES) == catalogue


def test_every_phrase_holds_a_word_that_can_match():
    blank = [
        f"{name}: {phrase!r}"
        for name, phrases in OP_PHRASES.items()
        for phrase in phrases
        if not goal_tokens(phrase)
    ]
    assert blank == []


def test_each_row_spells_its_phrases_once():
    repeated = [
        f"{name}: {phrase}"
        for name, phrases in OP_PHRASES.items()
        for phrase in phrases
        if phrases.count(phrase) > 1
    ]
    assert repeated == []


def test_word_forms_agree_by_prefix_and_plural():
    assert goal_tokens("Find the duplicate TRANSCRIPTS, please!") == (
        "find",
        "duplicate",
        "transcript",
        "please",
    )
    assert goal_tokens("what did we do with the class schedules") == ("class", "schedule")
    assert goal_tokens("the and of") == ()


def test_a_goal_with_no_meaningful_words_finds_nothing():
    assert find_operations("the and of") == []
    assert guide_status([]) == "insufficient"
    assert "corpus-kb operations" in NEXT_STEP["insufficient"]


def test_ranks_are_stable_and_bounded():
    goal = "find duplicate transcripts"
    first = find_operations(goal)
    second = find_operations(goal)
    shape = [(m.op.name, m.score, m.why) for m in first]
    assert shape == [(m.op.name, m.score, m.why) for m in second]
    assert 1 <= len(first) <= DEFAULT_K
    assert len(find_operations(goal, 1)) == 1
    assert len(find_operations(goal, MAX_K)) <= MAX_K


def test_the_top_match_explains_itself():
    top = find_operations("find duplicate transcripts")[0]
    assert top.op.name == "duplicates_screen"
    assert top.why  # the phrases that matched, as typed
    assert all(phrase in OP_PHRASES[top.op.name] for phrase in top.why)


def test_the_op_name_alone_finds_the_op():
    matches = find_operations("duplicates screen")
    assert [match.op.name for match in matches] == ["duplicates_screen"]


@pytest.mark.parametrize("k", [0, MAX_K + 1, -1, 2.5, True, "3"])
def test_an_out_of_range_k_is_rejected(k: object):
    with pytest.raises(ValueError, match="out of range"):
        find_operations("find duplicate transcripts", k)  # type: ignore[arg-type]


def test_a_non_text_goal_is_rejected():
    with pytest.raises(TypeError, match="expected text"):
        find_operations(None)  # type: ignore[arg-type]


def test_a_single_weak_match_stays_ambiguous():
    """A lone match under the resolve score is a hint, not a decision."""
    weak = find_operations("queue")
    assert guide_status([type(weak[0])(op=weak[0].op, why=weak[0].why, score=0.5)]) == "ambiguous"
