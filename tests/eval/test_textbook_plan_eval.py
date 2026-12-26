"""Tests for the textbook plan role evaluation (plan task 11).

The book-reading seam is a fake, so the suite stays hermetic and runs
on CI without the ``scan`` extra and without the golden books.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from corpus_kb.eval.golden_fetch import GoldenBook
from corpus_kb.eval.textbook_plan_eval import (
    ROLE_GATE_MACRO_F1,
    build_plan,
    evaluate_books,
    evaluate_roles,
    main,
    policy_savings,
    pool_role_evals,
)
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark
from corpus_kb.ingestion.strategies.textbook_plan import (
    AGGRESSIVE_POLICY,
    DEFAULT_POLICY,
    PlanNode,
    TextbookPlan,
    make_plan,
)
from corpus_kb.ingestion.strategies.textbook_roles import RoleLabel
from corpus_kb.ingestion.strategies.textbook_toc import TocNode

_TITLES = ("A Questions", "B Practice", "C Drill", "D Ideas", "E Ideas Two", "F Ideas Three")


def plan_node(title: str, role: str, policy: str = "deep") -> PlanNode:
    node = TocNode(title, 0, "bookmark", 1, 1, None, "plain text " * 20)
    return PlanNode(node, [title], role, 0.99, False, policy, 100)


def six_node_plan() -> TextbookPlan:
    nodes = [plan_node(t, "exercises" if i < 3 else "concept") for i, t in enumerate(_TITLES)]
    return TextbookPlan("Book", "sha", 6, "conservative", None, nodes, ())


def six_node_gold() -> dict[str, str]:
    roles = ("exercises", "exercises", "concept", "concept", "concept", "concept")
    return dict(zip(_TITLES, roles, strict=True))


def test_evaluate_roles_counts_and_gate() -> None:
    out = evaluate_roles(six_node_plan(), six_node_gold())
    assert out["per_role"]["exercises"] == {
        "tp": 2,
        "fp": 1,
        "fn": 0,
        "precision": 2 / 3,
        "recall": 1.0,
        "f1": 0.8,
    }
    assert out["gate_pass"] is (out["macro_f1"] >= 0.9 and out["concept_to_skip"] == 0)
    assert out["labeled"] == 6 and out["concept_to_skip"] == 0
    assert out["misses"] == [["C Drill", "concept", "exercises"]]


def test_evaluate_roles_counts_a_gold_concept_skipped() -> None:
    nodes = [plan_node("Index", "index", policy="skip"), plan_node("Ch 1", "concept")]
    plan = TextbookPlan("Book", "sha", 2, "conservative", None, nodes, ())
    out = evaluate_roles(plan, {"Index": "concept", "Ch 1": "concept"})
    assert out["concept_to_skip"] == 1 and out["gate_pass"] is False
    assert out["per_role"]["concept"]["fn"] == 1


def test_pool_role_evals_sums_confusion() -> None:
    first = evaluate_roles(six_node_plan(), six_node_gold())
    pooled = pool_role_evals([first, first])
    assert pooled["labeled"] == 12
    assert pooled["per_role"]["exercises"]["tp"] == 4
    assert pooled["misses"] == first["misses"] * 2


def test_policy_savings_tables_pages_and_proxy() -> None:
    pages = ["a" * 200, "what? why? how? when? try?", "q? a? b? c? tail"]
    nodes = [
        TocNode("Preface", 0, "bookmark", 1, 1, None, "a" * 200),
        TocNode("Ch 1. Ideas", 0, "bookmark", 2, 2, None, "what? why? how? when? try?"),
        TocNode("Review", 1, "bookmark", 3, 3, 1, "q? a? b? c? tail"),
    ]
    labels = [
        RoleLabel("front_matter", 0.99, False, False),
        RoleLabel("concept", 0.99, False, False),
        RoleLabel("exercises", 0.97, False, False),
    ]
    plans = {
        "conservative|B.pdf": make_plan("B", "s", pages, nodes, labels),
        "aggressive|B.pdf": make_plan(
            "B", "s", pages, nodes, labels, policy_name="aggressive", table=AGGRESSIVE_POLICY
        ),
    }
    tables = {"conservative": DEFAULT_POLICY, "aggressive": AGGRESSIVE_POLICY}
    out = policy_savings(plans, tables, page_texts={"B.pdf": pages})
    conservative = out["conservative"]["B.pdf"]
    aggressive = out["aggressive"]["B.pdf"]
    assert conservative["pages"] == {"deep": 1, "shallow": 2, "skip": 0}
    assert aggressive["pages"] == {"deep": 1, "shallow": 0, "skip": 2}
    assert conservative["exercise_dense_pages"] == 2
    assert conservative["exercise_dense_pages_in_exercises"] == 1
    assert conservative["exercise_dense_recall"] == 0.5


def test_policy_savings_groups_every_book_and_table() -> None:
    plan = six_node_plan()
    plans = {"conservative|A.pdf": plan, "conservative|B.pdf": plan, "aggressive|A.pdf": plan}
    out = policy_savings(plans, {"conservative": DEFAULT_POLICY, "aggressive": AGGRESSIVE_POLICY})
    assert sorted(out["conservative"]) == ["A.pdf", "B.pdf"]
    assert sorted(out["aggressive"]) == ["A.pdf"]


def _fake_book(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    book = GoldenBook(
        title="Fake", filename="fake.pdf", source_url="unused", sha256="x", license="CC-BY-4.0"
    )
    monkeypatch.setattr("corpus_kb.eval.textbook_plan_eval.load_manifest", lambda: [book])
    pages = ["intro " * 40, "body " * 60, "why? what? how? when? "]
    fake = (
        "f" * 64,
        [OutlineBookmark("Preface", 1, 0), OutlineBookmark("Chapter 1. Start", 2, 0)],
        pages,
    )
    monkeypatch.setattr("corpus_kb.eval.textbook_plan_eval.book_page_texts", lambda _: fake)
    (tmp_path / "fake.pdf").write_bytes(b"fake")
    return tmp_path


def test_evaluate_books_runs_the_full_pipeline_hermetically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    golden_dir = _fake_book(monkeypatch, tmp_path)
    book = GoldenBook(
        title="Fake", filename="fake.pdf", source_url="unused", sha256="x", license="CC-BY-4.0"
    )
    gold = {"books": {"fake.pdf": {"labels": {"Preface": "front_matter"}, "doubt": ["Preface"]}}}
    out = evaluate_books(golden_dir, [book], gold)
    roles = out["books"]["fake.pdf"]["roles"]
    assert roles["labeled"] == 1 and "macro_f1" in roles and "gate_pass" in roles
    assert out["books"]["fake.pdf"]["doubt"] == 1
    assert set(out["policy"]["conservative"]) == {"fake.pdf"}
    assert out["policy"]["conservative"]["fake.pdf"]["exercise_dense_pages"] == 1
    assert out["pooled"]["labeled"] == 1


def test_main_prints_a_json_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    golden_dir = _fake_book(monkeypatch, tmp_path)
    code = main(["--golden-dir", str(golden_dir)])
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert code == 0
    assert ROLE_GATE_MACRO_F1 == 0.90
    assert set(payload["books"]) == {"fake.pdf"}


def test_main_reports_when_no_book_is_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("corpus_kb.eval.textbook_plan_eval.load_manifest", lambda: [])
    assert main(["--golden-dir", str(tmp_path)]) == 2
    assert "no book" in capsys.readouterr().err


def test_build_plan_labels_and_policies_agree(tmp_path: Path) -> None:
    pages = ["intro " * 40, "body " * 60, "tail " * 60]
    bookmarks = [OutlineBookmark("Preface", 1, 0), OutlineBookmark("Chapter 1. Start", 2, 0)]
    plan = build_plan("Fake", "s" * 64, pages, bookmarks)
    assert plan.page_count == 3 and plan.policy_name == "conservative"
    # Decisive single votes after the fix round: an exact Preface hit is
    # front_matter (shallow); the numbered chapter stays concept (deep).
    assert [n.role for n in plan.nodes] == ["front_matter", "concept"]
    assert [n.review for n in plan.nodes] == [False, False]
    assert [n.policy for n in plan.nodes] == ["shallow", "deep"]
