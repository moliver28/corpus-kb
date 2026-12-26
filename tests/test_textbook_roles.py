"""The seven labeling functions and the shared weak-supervision aggregator."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

import corpus_kb.ingestion.strategies.textbook_roles as textbook_roles
from corpus_kb.coding.aggregation import MISSING, WeakSupervisionResult
from corpus_kb.ingestion.strategies.textbook_roles import (
    CANDIDATE_HEADINGS,
    N_SIGNALS,
    label_roles,
    role_signals,
)
from corpus_kb.ingestion.strategies.textbook_toc import ROLE_INDEX, ROLES, TocNode

FIXTURE = Path(__file__).parent / "fixtures" / "textbook_plan" / "openstax_toc.json"

EX, KT, RF, IX, FM, AP, CO = (
    ROLE_INDEX[r]
    for r in (
        "exercises",
        "key_terms",
        "references",
        "index",
        "front_matter",
        "appendix",
        "concept",
    )
)


def node(title, level=0, page=10, parent=None, text="plain text " * 50):
    return TocNode(title, level, "bookmark", page, page, parent, text)


def test_each_signal_votes_or_abstains():
    s = role_signals([node("The Big Picture")])
    assert (s == MISSING).all()
    s = role_signals([node("Review Questions")])
    assert s[0, 0] == EX
    s = role_signals([node("Questions and References")])
    assert s[0, 2] == MISSING
    s = role_signals([node("3.2. Cell Structure")])
    assert s[0, 3] == CO
    s = role_signals([node("Preface", page=3), node("Chapter 1. Start", page=10)])
    assert (s[0, 0], s[1, 3]) == (FM, CO)
    s = role_signals([node("Index")])
    assert (s[0, 0], s[0, 4]) == (IX, MISSING)
    s = role_signals([node("Chapter 1. Start", page=10), node("Preamble", page=3)])
    assert s[1, 4] == FM
    s = role_signals([node("Appendix C: Data Sets")])
    assert (s[0, 1], s[0, 4]) == (AP, MISSING)


def test_text_shape_votes_from_block_text():
    q = node("Block", text="What is life? Why? How? " * 20)
    r = node("Block", text="Smith, J. Journal of X. https://doi.org/10.1/x. Retrieved 2020. " * 10)
    i = node("Block", text="\n".join(f"term{k}, {100 + k}, {200 + k}" for k in range(30)))
    d = node("Block", text="Osmosis is the movement of water. Homeostasis refers to balance. " * 8)
    assert [role_signals([n])[0, 5] for n in (q, r, i, d)] == [EX, RF, IX, KT]


def test_parent_exact_votes_for_child():
    s = role_signals([node("Answer Key"), node("Chapter 10", 1, 500, 0)])
    assert s[1, 6] == EX


def test_parent_prefix_votes_for_child_and_a_root_has_no_parent():
    s = role_signals([node("Preface", page=3), node("About the Authors", 1, 4, 0)])
    assert (s[1, 1], s[0, 6]) == (FM, MISSING)


def test_signal_grid_shape_and_the_heading_set():
    s = role_signals([node("Preface"), node("Index")])
    assert s.shape == (2, N_SIGNALS)
    assert "key terms" in CANDIDATE_HEADINGS and "summary" in CANDIDATE_HEADINGS
    assert "review questions" in CANDIDATE_HEADINGS and "references" in CANDIDATE_HEADINGS
    assert "index" not in CANDIDATE_HEADINGS and "preface" not in CANDIDATE_HEADINGS


def test_label_roles_uses_the_shared_aggregator(monkeypatch):
    seen = {}

    def fake(signals, n_classes, *, min_signals, method="em"):
        seen.update(n_classes=n_classes, min_signals=min_signals, method=method)
        raise SystemExit

    monkeypatch.setattr(textbook_roles, "aggregate_signals", fake)
    with pytest.raises(SystemExit):
        label_roles([node("Preface", page=3)])
    assert seen == {"n_classes": len(ROLES), "min_signals": 3, "method": "vote"}


def test_label_roles_abstain_becomes_concept_review():
    labels = label_roles([node("The Big Picture"), node("Another One")])
    assert all(lab.role == "concept" and lab.review and lab.abstained for lab in labels)


def test_label_roles_maps_an_aggregator_abstain_to_concept_review(monkeypatch):
    def fake(signals, n_classes, *, min_signals, method="em"):
        return WeakSupervisionResult(
            status="ok",
            labels=np.array([CO]),
            probabilities=np.array([[0.2, 0.3, 0.5]]),
            signal_accuracy=None,
            abstain=np.array([True]),
            review=np.array([True]),
            detail="low confidence",
        )

    monkeypatch.setattr(textbook_roles, "aggregate_signals", fake)
    labels = label_roles([node("Preface", page=3)])
    assert (labels[0].role, labels[0].probability, labels[0].review, labels[0].abstained) == (
        "concept",
        0.5,
        True,
        True,
    )


def test_label_roles_empty_list_is_empty():
    assert label_roles([]) == []


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Preface", "front_matter"),
        ("Chapter 1. Essential Ideas", "concept"),
        ("Index", "index"),
        ("Appendix A. Appendix A: Review Exercises (Ch 3-13)", "appendix"),
        ("Glossary", "key_terms"),
        ("1.2. Phases and Classification of Matter", "concept"),
    ],
)
def test_golden_titles_label_correctly(title, expected):
    assert label_roles([node(title)])[0].role == expected


def test_confident_labels_carry_the_role_and_a_full_probability():
    label = label_roles([node("Review Questions")])[0]
    assert (label.role, label.abstained, label.review) == ("exercises", False, False)
    assert label.probability == pytest.approx(1.0)


def test_openstax_fixture_covers_the_three_golden_books():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["license"] == "CC-BY-4.0" and data["source"] == "OpenStax"
    assert set(data["books"]) == {
        "ConceptsOfBiology-LR.pdf",
        "IntroductoryStatistics-OP.pdf",
        "Chemistry2e-OP.pdf",
    }
    for name, book in data["books"].items():
        assert len(book["sha256"]) == 64, name
        assert isinstance(book["pages"], int) and book["pages"] > 100, name
        assert book["bookmarks"], name
        for row in book["bookmarks"][:5]:
            assert len(row) == 3 and row[0] >= 1 and row[1] in (0, 1) and row[2], name
