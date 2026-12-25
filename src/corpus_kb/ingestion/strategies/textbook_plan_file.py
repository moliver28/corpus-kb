"""The saved textbook plan file: path, atomic write, and tolerant read.

``save_plan`` writes ``<cache_dir>/plans/<file_sha256>.json`` through a
temporary file in the same directory. ``load_plan`` returns None for a
missing file, bad JSON, or another schema, so stale or corrupt plans
never apply.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from corpus_kb.ingestion.strategies.textbook_toc import SEPARATOR, TocNode

if TYPE_CHECKING:
    from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan

_NODE_KEYS = [
    "path",
    "role",
    "probability",
    "review",
    "policy",
    "override",
    "start_page",
    "end_page",
    "est_tokens",
]


def plan_path(cache_dir: Path | str, file_sha256: str) -> Path:
    """The plan file for one file digest."""
    return Path(cache_dir) / "plans" / f"{file_sha256}.json"


def _node_row(plan_node: PlanNode) -> dict[str, object]:
    """The saved JSON row for one node, keys in contract order."""
    node = plan_node.node
    head = (plan_node.path, plan_node.role, plan_node.probability, plan_node.review)
    tail = (plan_node.policy, plan_node.override, node.start_page, node.end_page)
    return dict(zip(_NODE_KEYS, head + tail + (plan_node.est_tokens,), strict=True))


def save_plan(plan: TextbookPlan, cache_dir: Path | str) -> Path:
    """Write the plan JSON atomically and return its path."""
    from corpus_kb.ingestion.strategies.textbook_plan import PLAN_SCHEMA

    target = plan_path(cache_dir, plan.file_sha256)
    target.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "schema": PLAN_SCHEMA,
        "file_sha256": plan.file_sha256,
        "title": plan.title,
        "page_count": plan.page_count,
        "policy_name": plan.policy_name,
        "budget_tokens": plan.budget_tokens,
        "nodes": [_node_row(plan_node) for plan_node in plan.nodes],
    }
    handle, name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        json.dump(body, stream, indent=1)
    return Path(name).replace(target)


def _plan_node(row: dict[str, object], path: list[str], parent: int | None) -> PlanNode:
    """Rebuild one PlanNode from a saved row."""
    kind = "heading" if parent is not None else "bookmark"
    start, end = int(row["start_page"]), int(row["end_page"])
    node = TocNode(path[-1], len(path) - 1, kind, start, end, parent, "")
    override = None if row["override"] is None else str(row["override"])
    role, probability = str(row["role"]), float(row["probability"])
    review, tokens = bool(row["review"]), int(row["est_tokens"])
    from corpus_kb.ingestion.strategies.textbook_plan import PlanNode

    return PlanNode(node, path, role, probability, review, str(row["policy"]), tokens, override)


def load_plan(cache_dir: Path | str, file_sha256: str) -> TextbookPlan | None:
    """Read a saved plan, or None for a missing, corrupt, or alien file."""
    from corpus_kb.ingestion.strategies.textbook_plan import PLAN_SCHEMA, TextbookPlan

    try:
        body = json.loads(plan_path(cache_dir, file_sha256).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict) or body.get("schema") != PLAN_SCHEMA:
        return None
    index_by_key: dict[str, int] = {}
    plan_nodes: list[PlanNode] = []
    for position, row in enumerate(body["nodes"]):
        path = [str(title) for title in row["path"]]
        parent = index_by_key.get(SEPARATOR.join(path[:-1]))
        plan_nodes.append(_plan_node(row, path, parent))
        index_by_key[SEPARATOR.join(path)] = position
    budget = body["budget_tokens"]
    flag = None if budget is None else int(budget)
    title, sha = str(body["title"]), str(body["file_sha256"])
    pages, name = int(body["page_count"]), str(body["policy_name"])
    return TextbookPlan(title, sha, pages, name, flag, plan_nodes, (), [])
