"""Textbook plans: policies, budgets, overrides, and the plan file."""

from __future__ import annotations

import json

from corpus_kb.chunking.hierarchy import estimate_tokens
from corpus_kb.ingestion.strategies import textbook_plan
from corpus_kb.ingestion.strategies.textbook_cover import cover_spend
from corpus_kb.ingestion.strategies.textbook_plan import (
    AGGRESSIVE_POLICY,
    DEFAULT_POLICY,
    LLM_CALLS_PER_DEEP_CHUNK,
    PLAN_SCHEMA,
    POLICIES,
    ROLE_PRIORITY,
    SKIP_MIN_PROBABILITY,
    PlanNode,
    RoleLabel,
    TextbookPlan,
    TocNode,
    apply_budget,
    load_plan,
    make_plan,
    node_policy,
    overrides_from,
    plan_path,
    save_plan,
    summary_dict,
)
from corpus_kb.ingestion.strategies.textbook_toc import path_key


def test_policy_tables_match_the_spec():
    assert POLICIES == ("deep", "shallow", "skip")
    assert PLAN_SCHEMA == "textbook-plan/1"
    assert SKIP_MIN_PROBABILITY == 0.9 and LLM_CALLS_PER_DEEP_CHUNK == 2
    assert ROLE_PRIORITY == (
        "front_matter",
        "appendix",
        "references",
        "exercises",
        "key_terms",
        "summary",
        "concept",
    )
    deep = {"concept", "summary", "key_terms"}
    for role in deep:
        assert DEFAULT_POLICY[role] == "deep" and AGGRESSIVE_POLICY[role] == "deep"
    assert DEFAULT_POLICY["index"] == "shallow" and AGGRESSIVE_POLICY["index"] == "skip"
    assert AGGRESSIVE_POLICY["appendix"] == "shallow"
    for role in ("exercises", "front_matter", "references"):
        assert DEFAULT_POLICY[role] == "shallow" and AGGRESSIVE_POLICY[role] == "skip"


def test_node_policy_skip_needs_confidence():
    assert node_policy("index", 0.97, False, AGGRESSIVE_POLICY) == "skip"
    assert node_policy("index", 0.70, False, AGGRESSIVE_POLICY) == "shallow"
    assert node_policy("index", 0.97, True, AGGRESSIVE_POLICY) == "shallow"
    assert node_policy("concept", 0.97, False, DEFAULT_POLICY) == "deep"


def test_make_plan_counts_pages_and_tokens(tmp_path):
    pages = ["a" * 400, "b" * 400, "c" * 400]
    nodes = [
        TocNode("Preface", 0, "bookmark", 1, 1, None, "a" * 400),
        TocNode("Index", 0, "bookmark", 2, 3, None, "b" * 400 + "c" * 400),
    ]
    labels = [
        RoleLabel("front_matter", 0.99, False, False),
        RoleLabel("index", 0.99, False, False),
    ]
    plan = make_plan("Book", "abc", pages, nodes, labels)
    assert [p.policy for p in plan.nodes] == ["shallow", "shallow"]
    assert plan.totals()["pages"] == {"deep": 0, "shallow": 3, "skip": 0}
    assert plan.totals()["est_tokens"]["shallow"] == 300
    assert plan.page_count == 3 and plan.policy_name == "conservative"


def test_make_plan_reports_est_llm_tokens_and_the_aggressive_table():
    nodes = [
        TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400),
        TocNode("Index", 0, "bookmark", 2, 2, None, "y" * 400),
    ]
    labels = [RoleLabel("concept", 0.99, False, False), RoleLabel("index", 0.99, False, False)]
    plan = make_plan("Book", "abc", ["x" * 400, "y" * 400], nodes, labels)
    assert plan.totals()["est_llm_tokens"] == {"deep": 200, "shallow": 0, "skip": 0}
    hard = make_plan(
        "Book",
        "abc",
        ["x" * 400, "y" * 400],
        nodes,
        labels,
        policy_name="aggressive",
        table=AGGRESSIVE_POLICY,
    )
    assert [p.policy for p in hard.nodes] == ["deep", "skip"]


def test_budget_demotes_low_priority_roles_first():
    exercises = PlanNode(
        TocNode("A", 0, "bookmark", 1, 1, None, ""), ["A"], "exercises", 0.99, False, "deep", 100
    )
    index = PlanNode(
        TocNode("B", 0, "bookmark", 2, 2, None, ""), ["B"], "index", 0.99, False, "deep", 100
    )
    out = apply_budget([exercises, index], 250)
    # One demotion fits the budget; exercises sits lower in the role
    # order than index, so it loses deep first.
    assert [p.policy for p in out] == ["shallow", "deep"]


def test_budget_never_pushes_concept_or_summary_below_shallow():
    one = PlanNode(
        TocNode("A", 0, "bookmark", 1, 1, None, "a" * 40),
        ["A"],
        "concept",
        0.99,
        False,
        "deep",
        100,
    )
    two = PlanNode(
        TocNode("B", 0, "bookmark", 2, 2, None, "b" * 40),
        ["B"],
        "concept",
        0.99,
        False,
        "shallow",
        100,
    )
    three = PlanNode(
        TocNode("C", 0, "bookmark", 3, 3, None, "c" * 40),
        ["C"],
        "front_matter",
        0.99,
        False,
        "shallow",
        50,
    )
    out = apply_budget([one, two, three], 10)
    # Every deep block demotes first; the shallow front-matter block never
    # reaches skip while a deep alternative exists.
    assert [p.policy for p in out] == ["shallow", "shallow", "shallow"]


def test_budget_prefers_the_larger_block_within_one_role():
    small = PlanNode(
        TocNode("a", 0, "bookmark", 1, 1, None, "a" * 40),
        ["a"],
        "exercises",
        0.99,
        False,
        "deep",
        25,
    )
    large = PlanNode(
        TocNode("b", 0, "bookmark", 2, 2, None, "b" * 40),
        ["b"],
        "exercises",
        0.99,
        False,
        "deep",
        75,
    )
    deep = PlanNode(
        TocNode("c", 0, "bookmark", 3, 3, None, "c" * 40), ["c"], "index", 0.99, False, "deep", 10
    )
    out = apply_budget([small, large, deep], 30)
    # Both exercises blocks carry no unique term; the larger demotes first,
    # so the small exercises block loses deep before the tiny index block.
    assert [p.policy for p in out] == ["shallow", "shallow", "deep"]


def test_save_load_round_trip_and_corrupt_file(tmp_path):
    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
    )
    path = save_plan(plan, tmp_path)
    assert path == plan_path(tmp_path, "abc") and load_plan(tmp_path, "abc").nodes == plan.nodes
    path.write_text("{not json", encoding="utf-8")
    assert load_plan(tmp_path, "abc") is None and load_plan(tmp_path, "zzz") is None


def test_load_plan_rejects_another_schema(tmp_path):
    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
    )
    path = save_plan(plan, tmp_path)
    body = json.loads(path.read_text(encoding="utf-8"))
    body["schema"] = "textbook-plan/2"
    path.write_text(json.dumps(body), encoding="utf-8")
    assert load_plan(tmp_path, "abc") is None


def test_saved_node_rows_carry_the_contract_keys(tmp_path):
    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
    )
    body = json.loads(save_plan(plan, tmp_path).read_text(encoding="utf-8"))
    assert set(body) == {
        "schema",
        "file_sha256",
        "title",
        "page_count",
        "policy_name",
        "budget_tokens",
        "nodes",
    }
    assert set(body["nodes"][0]) == {
        "path",
        "role",
        "probability",
        "review",
        "policy",
        "override",
        "start_page",
        "end_page",
        "est_tokens",
    }


def test_overrides_apply_by_path_and_report_unknown():
    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
        overrides={"Ch 1": "shallow", "Nope": "skip"},
    )
    assert (plan.nodes[0].policy, plan.nodes[0].override) == ("shallow", "shallow")
    assert plan.warnings[0].startswith("override matched no block:")


def test_a_role_override_changes_the_policy_through_the_table():
    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
        overrides={"Ch 1": "index"},
    )
    assert (plan.nodes[0].role, plan.nodes[0].policy, plan.nodes[0].override) == (
        "index",
        "shallow",
        "index",
    )


def test_path_key_property_and_by_path():
    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
    )
    assert plan.nodes[0].path_key == "Ch 1"
    assert plan.by_path()["Ch 1"] is plan.nodes[0]
    assert overrides_from(plan) == {}


def test_summary_dict_counts_nodes_roles_and_reviews():
    nodes = [
        TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400),
        TocNode("Preface", 0, "bookmark", 2, 2, None, "p" * 400),
    ]
    labels = [RoleLabel("concept", 0.99, False, False), RoleLabel("front_matter", 0.5, True, False)]
    plan = make_plan("Book", "abc", ["x" * 400, "p" * 400], nodes, labels)
    body = summary_dict(plan)
    assert body["nodes"] == 2 and body["review_count"] == 1 and body["override_count"] == 0
    assert body["roles"] == {
        "concept": 1,
        "summary": 0,
        "key_terms": 0,
        "exercises": 0,
        "references": 0,
        "index": 0,
        "front_matter": 1,
        "appendix": 0,
    }
    assert body["policy_name"] == "conservative"
    assert plan.totals()["nodes"] == 2


def test_est_tokens_uses_the_shared_estimator():
    assert estimate_tokens("x" * 400) == 100
    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
    )
    assert plan.nodes[0].est_tokens == 100
    assert path_key([plan.nodes[0].node], 0) == "Ch 1"


def test_textbook_plan_by_default_has_no_budget_and_no_warnings():
    plan = TextbookPlan(
        title="Book",
        file_sha256="abc",
        page_count=1,
        policy_name="conservative",
        budget_tokens=None,
        nodes=[],
        warnings=(),
    )
    assert plan.budget_tokens is None and plan.warnings == ()
    assert plan.totals()["pages"] == {"deep": 0, "shallow": 0, "skip": 0}


def _budget_row(title: str, role: str, policy: str, est_tokens: int, text: str) -> PlanNode:
    node = TocNode(title, 0, "bookmark", 1, 1, None, text)
    return PlanNode(node, [title], role, 0.99, False, policy, est_tokens)


def test_budget_demotes_non_cover_blocks_first():
    gloss = _budget_row("Key Terms", "key_terms", "deep", 100, "osmosis\nwater through a wall")
    concept = _budget_row("Cells", "concept", "deep", 100, "Osmosis is water transport.")
    exercises = _budget_row("Drills", "exercises", "shallow", 50, "Osmosis review questions.")
    out = apply_budget([gloss, concept, exercises], 200)
    # The gloss block owns the only term, so it is the cover: it stays deep
    # while the zero-unique concept block demotes to shallow first. The
    # shallow exercises block never reaches skip while a deep block remains.
    assert [p.policy for p in out] == ["deep", "shallow", "shallow"]


def test_budget_at_cover_spend_keeps_the_gloss_block_deep():
    pages = ["p" * 400, "c" * 400, "q" * 400]
    nodes = [
        TocNode("Key Terms", 0, "bookmark", 1, 1, None, "osmosis\nwater through a wall"),
        TocNode("Cells", 0, "bookmark", 2, 2, None, "Osmosis is water transport."),
        TocNode("Drills", 0, "bookmark", 3, 3, None, "Osmosis review questions."),
    ]
    labels = [
        RoleLabel("key_terms", 0.99, False, False),
        RoleLabel("concept", 0.99, False, False),
        RoleLabel("exercises", 0.99, False, False),
    ]
    base = make_plan("Book", "abc", pages, nodes, labels)
    pinned = cover_spend(base.nodes)
    assert pinned == base.nodes[0].est_tokens * LLM_CALLS_PER_DEEP_CHUNK
    demoted = make_plan("Book", "abc", pages, nodes, labels, budget_tokens=pinned)
    assert demoted.budget_tokens == pinned
    assert [p.policy for p in demoted.nodes] == ["deep", "shallow", "shallow"]
    deep_spend = sum(
        p.est_tokens * LLM_CALLS_PER_DEEP_CHUNK for p in demoted.nodes if p.policy == "deep"
    )
    assert deep_spend == pinned


def test_budget_below_cover_spend_demotes_cover_blocks_by_role_priority():
    small = _budget_row("Key Terms", "key_terms", "deep", 50, "osmosis\nwater through a wall")
    large = _budget_row("Glossary", "key_terms", "deep", 80, "diffusion\nthe spread of particles")
    out = apply_budget([small, large], 100)
    # Both blocks carry one unique term, so both sit in the cover; the
    # larger token estimate demotes first inside the shared role.
    assert [p.policy for p in out] == ["deep", "shallow"]


def test_cover_spend_counts_only_deep_cover_blocks():
    deep = _budget_row("Key Terms", "key_terms", "deep", 100, "osmosis\nwater through a wall")
    mention = _budget_row("Cells", "concept", "deep", 40, "Osmosis is water transport.")
    shallow = _budget_row("Extra", "key_terms", "shallow", 30, "osmosis\nmore gloss text")
    assert cover_spend([deep, mention, shallow]) == 200
    assert cover_spend([shallow]) == 0


def test_budget_none_never_runs_the_demotion_pass(monkeypatch):
    def boom(nodes, budget_tokens):
        raise AssertionError("apply_budget ran without a budget")

    monkeypatch.setattr(textbook_plan, "apply_budget", boom)
    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
    )
    assert plan.budget_tokens is None
    assert [p.policy for p in plan.nodes] == ["deep"]
