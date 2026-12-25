"""Score the automatic textbook block roles against the hand labels.

``evaluate_roles`` compares each plan node's role with the gold label at
the same path, per book and pooled. The role gate: pooled macro-F1 at
least ``ROLE_GATE_MACRO_F1`` and no gold ``concept`` block left with the
``skip`` policy. ``policy_savings`` reports pages and estimated tokens
by policy for each policy table, plus a lexicon-free recall proxy: the
share of question-dense pages whose last block is labeled exercises.

Run: ``python -m corpus_kb.eval.textbook_plan_eval --golden-dir <dir>``
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from corpus_kb.eval.golden_fetch import GoldenBook, default_dir, load_manifest
from corpus_kb.eval.textbook_plan_golden_dump import book_page_texts, load_gold
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark
from corpus_kb.ingestion.strategies.textbook_plan import (
    AGGRESSIVE_POLICY,
    DEFAULT_POLICY,
    TextbookPlan,
    make_plan,
)
from corpus_kb.ingestion.strategies.textbook_roles import CANDIDATE_HEADINGS, label_roles
from corpus_kb.ingestion.strategies.textbook_toc import ROLES, build_toc_tree

__all__ = [
    "ROLE_GATE_MACRO_F1",
    "build_plan",
    "evaluate_books",
    "evaluate_roles",
    "main",
    "policy_savings",
    "pool_role_evals",
]

#: The role gate floor for the pooled macro-F1.
ROLE_GATE_MACRO_F1 = 0.90
#: A page with this many question marks counts as exercise dense.
DENSE_QUESTIONS = 4
#: The two policy tables the eval reports.
TABLES = {"conservative": DEFAULT_POLICY, "aggressive": AGGRESSIVE_POLICY}


def build_plan(
    title: str,
    file_sha256: str,
    page_texts: list[str],
    bookmarks: list[OutlineBookmark],
    *,
    policy_name: str = "conservative",
    table: dict[str, str] | None = None,
) -> TextbookPlan:
    """Build one book's plan: block tree, roles, policies, page attribution."""
    nodes = build_toc_tree(bookmarks, page_texts, CANDIDATE_HEADINGS)
    labels = label_roles(nodes)
    return make_plan(
        title, file_sha256, page_texts, nodes, labels, policy_name=policy_name, table=table
    )


def _role_report(
    counts: dict[str, list[int]],
    labeled: int,
    review: int,
    concept_to_skip: int,
    misses: list[list[str]],
) -> dict[str, object]:
    """Per-role precision, recall, F1, the macro-F1, and the gate call."""
    per_role: dict[str, dict[str, float | int]] = {}
    for role in ROLES:
        tp, fp, fn = counts[role]
        if tp + fp + fn == 0:
            continue
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_role[role] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
    macro = sum(row["f1"] for row in per_role.values()) / len(per_role) if per_role else 0.0
    macro_f1 = round(macro, 6)
    gate_pass = bool(macro_f1 >= ROLE_GATE_MACRO_F1 and concept_to_skip == 0)
    return {
        "per_role": per_role,
        "macro_f1": macro_f1,
        "labeled": labeled,
        "review": review,
        "concept_to_skip": concept_to_skip,
        "gate_pass": gate_pass,
        "misses": misses,
    }


def evaluate_roles(plan: TextbookPlan, labels: dict[str, str]) -> dict[str, object]:
    """Compare the plan node roles with the gold labels at the same paths.

    ``misses`` lists every ``[path, gold, predicted]`` disagreement, so a
    failed gate can name its blocks.
    """
    by_path = plan.by_path()
    counts = {role: [0, 0, 0] for role in ROLES}
    misses: list[list[str]] = []
    concept_to_skip = 0
    for path in sorted(labels):
        gold = labels[path]
        row = by_path.get(path)
        predicted = "<no block>" if row is None else row.role
        if row is not None and gold == "concept" and row.policy == "skip":
            concept_to_skip += 1
        if gold == predicted:
            counts[gold][0] += 1
        else:
            misses.append([path, gold, predicted])
            counts[gold][2] += 1
            if predicted in counts:
                counts[predicted][1] += 1
    review = sum(node.review for node in plan.nodes)
    return _role_report(counts, len(labels), review, concept_to_skip, misses)


def pool_role_evals(evals: Iterable[dict[str, Any]]) -> dict[str, object]:
    """Sum the per-book role evals into one pooled eval."""
    counts = {role: [0, 0, 0] for role in ROLES}
    labeled = review = concept_to_skip = 0
    misses: list[list[str]] = []
    for out in evals:
        labeled += int(out["labeled"])
        review += int(out["review"])
        concept_to_skip += int(out["concept_to_skip"])
        misses.extend(out["misses"])
        for role, row in out["per_role"].items():
            got = counts[role]
            got[0] += int(row["tp"])
            got[1] += int(row["fp"])
            got[2] += int(row["fn"])
    return _role_report(counts, labeled, review, concept_to_skip, misses)


def _dense_pages(page_texts: list[str], page_count: int) -> list[int]:
    """The 1-based pages with four or more question marks."""
    return [
        number
        for number, text in enumerate(page_texts, 1)
        if number <= page_count and text.count("?") >= DENSE_QUESTIONS
    ]


def _page_owner_role(plan: TextbookPlan, page: int) -> str | None:
    """The role of the deepest block whose page span covers ``page``."""
    covering = [n for n in plan.nodes if n.node.start_page <= page <= n.node.end_page]
    if not covering:
        return None
    owner = max(covering, key=lambda n: (n.node.start_page, n.node.level))
    return owner.role


def _book_savings(plan: TextbookPlan, texts: list[str] | None) -> dict[str, object]:
    """One book's totals by policy, plus the dense-page recall proxy."""
    totals = plan.totals()
    body: dict[str, object] = {
        "pages": totals["pages"],
        "est_tokens": totals["est_tokens"],
        "est_llm_tokens": totals["est_llm_tokens"],
    }
    if texts is None:
        return body
    dense = _dense_pages(texts, plan.page_count)
    hits = [page for page in dense if _page_owner_role(plan, page) == "exercises"]
    body["exercise_dense_pages"] = len(dense)
    body["exercise_dense_pages_in_exercises"] = len(hits)
    body["exercise_dense_recall"] = len(hits) / len(dense) if dense else 0.0
    return body


def policy_savings(
    plans: dict[str, TextbookPlan],
    tables: dict[str, dict[str, str]],
    *,
    page_texts: dict[str, list[str]] | None = None,
) -> dict[str, object]:
    """Pages and estimated tokens by policy for each table, per book.

    ``plans`` keys are ``"<table>|<book>"`` rows, each plan built with
    that table. ``page_texts``, keyed by book filename, adds the
    exercise dense recall proxy.
    """
    out: dict[str, object] = {}
    for table_name in tables:
        per_book: dict[str, object] = {}
        for key in sorted(plans):
            plan_table, separator, book = key.partition("|")
            if separator and plan_table == table_name:
                texts = page_texts.get(book) if page_texts is not None else None
                per_book[book] = _book_savings(plans[key], texts)
        out[table_name] = per_book
    return out


def evaluate_books(
    golden_dir: Path, books: list[GoldenBook], gold: dict[str, Any]
) -> dict[str, object]:
    """Build both tables' plans per book, then score roles and savings."""
    per_book: dict[str, object] = {}
    evals: list[dict[str, object]] = []
    plans: dict[str, TextbookPlan] = {}
    texts: dict[str, list[str]] = {}
    for book in books:
        opened = book_page_texts(golden_dir / book.filename)
        if opened is None:
            continue
        sha, bookmarks, page_texts = opened
        entries = gold.get("books", {}).get(book.filename, {})
        labels: dict[str, str] = entries.get("labels", {})
        conservative = build_plan(book.title, sha, page_texts, bookmarks)
        aggressive = build_plan(
            book.title,
            sha,
            page_texts,
            bookmarks,
            policy_name="aggressive",
            table=TABLES["aggressive"],
        )
        out = evaluate_roles(conservative, labels)
        per_book[book.filename] = {"roles": out, "doubt": len(entries.get("doubt", []))}
        evals.append(out)
        plans[f"conservative|{book.filename}"] = conservative
        plans[f"aggressive|{book.filename}"] = aggressive
        texts[book.filename] = page_texts
    return {
        "books": per_book,
        "pooled": pool_role_evals(evals),
        "policy": policy_savings(plans, TABLES, page_texts=texts),
    }


def main(argv: list[str] | None = None) -> int:
    """Score roles and policy savings over the golden books; print JSON."""
    parser = argparse.ArgumentParser(description="Score textbook plan roles against hand labels.")
    parser.add_argument("--golden-dir", type=Path, default=None, help="The golden book directory.")
    args = parser.parse_args(argv)
    golden_dir = args.golden_dir.expanduser() if args.golden_dir else default_dir()
    books = [book for book in load_manifest() if (golden_dir / book.filename).exists()]
    if not books:
        print("no book to run: pass --golden-dir with the golden books", file=sys.stderr)
        return 2
    payload = evaluate_books(golden_dir, books, load_gold())
    print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
