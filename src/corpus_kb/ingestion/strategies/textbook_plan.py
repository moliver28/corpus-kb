"""A textbook plan: role, policy, and token estimate per block, saved to
``<cache_dir>/plans/<file_sha256>.json`` with user-editable overrides."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from corpus_kb.chunking.hierarchy import estimate_tokens
from corpus_kb.ingestion.strategies.textbook_cover import (
    LLM_CALLS_PER_DEEP_CHUNK as LLM_CALLS_PER_DEEP_CHUNK,
)
from corpus_kb.ingestion.strategies.textbook_cover import gloss_cover as gloss_cover
from corpus_kb.ingestion.strategies.textbook_cover import pinned_budget as pinned_budget
from corpus_kb.ingestion.strategies.textbook_plan_file import (
    load_plan as load_plan,
)
from corpus_kb.ingestion.strategies.textbook_plan_file import (
    plan_path as plan_path,
)
from corpus_kb.ingestion.strategies.textbook_plan_file import (
    save_plan as save_plan,
)
from corpus_kb.ingestion.strategies.textbook_roles import RoleLabel
from corpus_kb.ingestion.strategies.textbook_toc import (
    ROLES,
    SEPARATOR,
    TocNode,
    attribute_pages,
    node_path,
    page_owner,
)

PLAN_SCHEMA = "textbook-plan/1"
POLICIES = ("deep", "shallow", "skip")
_ROLE_ORDER = "front_matter appendix references exercises key_terms summary concept"
ROLE_PRIORITY = tuple(_ROLE_ORDER.split())
SKIP_MIN_PROBABILITY = 0.9

# "role conservative aggressive"; the spec's two policy tables. The
# conservative table holds no skip cell on purpose: skip drops a block's
# text from the ingest, and an index is a lexical anchor set, so it stays
# embedded without model work. Under the shipped conservative table skip
# is reachable only through budget demotions or overrides; the aggressive
# eval table still skips the droppable roles outright.
_TABLE_SPEC = (
    "concept deep deep;summary deep deep;key_terms deep deep;exercises shallow skip;"
    "appendix shallow shallow;front_matter shallow skip;references shallow skip;"
    "index shallow skip"
)
DEFAULT_POLICY = {row.split()[0]: row.split()[1] for row in _TABLE_SPEC.split(";")}
AGGRESSIVE_POLICY = {row.split()[0]: row.split()[2] for row in _TABLE_SPEC.split(";")}
# Budget demotions run in this order; a role missing from it (index) goes last.
_DEMOTE_ORDER = {role: position for position, role in enumerate(ROLE_PRIORITY)}


@dataclass
class PlanNode:
    """One block's plan row. ``path`` holds the titles from the root."""

    node: TocNode
    path: list[str]
    role: str
    probability: float
    review: bool
    policy: str
    est_tokens: int
    override: str | None = None

    @property
    def path_key(self) -> str:
        """The path as one string, the key overrides match on."""
        return SEPARATOR.join(self.path)


@dataclass
class TextbookPlan:
    """The whole book's plan. ``page_policies`` is derived data: the policy
    of the block that owns each page (index 0 is page 1). It is not saved."""

    title: str
    file_sha256: str
    page_count: int
    policy_name: str
    budget_tokens: int | None
    nodes: list[PlanNode]
    warnings: tuple[str, ...]
    page_policies: list[str] = field(default_factory=list, compare=False, repr=False)
    #: The book's own bold-serif term spans, aggregated from the parsed
    #: items. Derived data like ``page_policies``: not saved to the plan file.
    bold_terms: tuple[str, ...] = ()

    def by_path(self) -> dict[str, PlanNode]:
        """The nodes keyed by their path string."""
        return {plan_node.path_key: plan_node for plan_node in self.nodes}

    def totals(self) -> dict[str, object]:
        """Node, role, page, and token counts, keyed by name."""
        roles: dict[str, int] = dict.fromkeys(ROLES, 0)
        pages: dict[str, int] = dict.fromkeys(POLICIES, 0)
        tokens: dict[str, int] = dict.fromkeys(POLICIES, 0)
        llm: dict[str, int] = dict.fromkeys(POLICIES, 0)
        for plan_node in self.nodes:
            roles[plan_node.role] += 1
            tokens[plan_node.policy] += plan_node.est_tokens
            if plan_node.policy == "deep":
                llm["deep"] += plan_node.est_tokens * LLM_CALLS_PER_DEEP_CHUNK
        for policy in self.page_policies:
            pages[policy] += 1
        return {
            "nodes": len(self.nodes),
            "roles": roles,
            "pages": pages,
            "est_tokens": tokens,
            "est_llm_tokens": llm,
        }


def node_policy(role: str, probability: float, review: bool, table: dict[str, str]) -> str:
    """The table policy for a role; a skip needs confidence and no review."""
    policy = table[role]
    if policy == "skip" and (probability < SKIP_MIN_PROBABILITY or review):
        return "shallow"
    return policy


def _page_policies(
    nodes: Sequence[TocNode], rows: list[PlanNode], texts: Sequence[str]
) -> list[str]:
    """Attribute each page to the node that owns its last piece. A page with
    no piece counts to the block open at its start, else to skip. Page
    counts sum to the page count."""
    owner: dict[int, int] = {}
    for piece in attribute_pages(nodes, texts):
        owner[piece.page] = piece.node
    policies: list[str] = []
    for page in range(1, len(texts) + 1):
        index = owner.get(page, page_owner(nodes, page))
        policies.append("skip" if index is None else rows[index].policy)
    return policies


def make_plan(
    title: str,
    file_sha256: str,
    page_texts: Sequence[str],
    nodes: Sequence[TocNode],
    labels: Sequence[RoleLabel],
    *,
    policy_name: str = "conservative",
    table: dict[str, str] | None = None,
    budget_tokens: int | None = None,
    overrides: dict[str, str] | None = None,
    pin_cover: bool = False,
) -> TextbookPlan:
    """Build the plan: policy per node, overrides by path, pages attributed.

    ``pin_cover`` derives the budget from the gloss cover when none is
    given, so a preview and the ingest demote the same blocks."""
    chosen = DEFAULT_POLICY if table is None else table
    warnings: list[str] = []
    used: set[str] = set()
    plan_nodes: list[PlanNode] = []
    node_list = list(nodes)
    for index, node in enumerate(node_list):
        lab = labels[index]
        path = node_path(node_list, index)
        role, fixed_policy, override_value = lab.role, None, None
        key = SEPARATOR.join(path)
        if overrides is not None and key in overrides:
            value = overrides[key]
            used.add(key)
            override_value = value
            if value in ROLES:
                role = value
            elif value in POLICIES:
                fixed_policy = value
            else:
                warnings.append(f"override value is not a role or policy: {value}")
        policy = fixed_policy or node_policy(role, lab.probability, lab.review, chosen)
        tokens = estimate_tokens(node.text)
        prob, review = lab.probability, lab.review
        row = PlanNode(node, path, role, prob, review, policy, tokens, override_value)
        plan_nodes.append(row)
    for key in overrides or {}:
        if key not in used:
            warnings.append(f"override matched no block: {key}")
    if budget_tokens is None and pin_cover:
        budget_tokens = pinned_budget(plan_nodes)
    if budget_tokens is not None:
        plan_nodes = apply_budget(plan_nodes, budget_tokens)
    sha, pages, name = file_sha256, len(page_texts), policy_name
    pgs = _page_policies(node_list, plan_nodes, page_texts)
    return TextbookPlan(title, sha, pages, name, budget_tokens, plan_nodes, tuple(warnings), pgs)


def apply_budget(nodes: list[PlanNode], budget_tokens: int) -> list[PlanNode]:
    """Demote blocks, lowest priority first, until the spend fits.

    Blocks outside the gloss cover demote before cover blocks; each
    group runs in role priority, largest token estimate first. Deep
    blocks demote to shallow first: that is the spend-reducing step and
    the zero-loss floor. Already-shallow non-gloss roles reach skip only
    when no deep block is left and the spend still does not fit.
    """
    out = [replace(plan_node) for plan_node in nodes]
    cover = gloss_cover(out)

    def spend() -> int:
        return sum(p.est_tokens * LLM_CALLS_PER_DEEP_CHUNK for p in out if p.policy == "deep")

    def pool(policy: str) -> list[tuple[bool, int, int, int]]:
        return [
            (
                position in cover,
                _DEMOTE_ORDER.get(p.role, len(ROLE_PRIORITY)),
                -p.est_tokens,
                position,
            )
            for position, p in enumerate(out)
            if p.policy == policy and (policy == "deep" or p.role not in ("concept", "summary"))
        ]

    while spend() > budget_tokens:
        deep_pool = pool("deep")
        if deep_pool:
            out[min(deep_pool)[3]].policy = "shallow"
            continue
        shallow_pool = pool("shallow")
        if shallow_pool:
            out[min(shallow_pool)[3]].policy = "skip"
            continue
        break
    return out


def overrides_from(plan: TextbookPlan) -> dict[str, str]:
    """The saved override edits, keyed by path string."""
    return {n.path_key: n.override for n in plan.nodes if n.override}


def summary_dict(plan: TextbookPlan) -> dict[str, object]:
    """The totals plus review, override, and policy names, for one envelope."""
    body = plan.totals()
    body["review_count"] = sum(plan_node.review for plan_node in plan.nodes)
    body["override_count"] = sum(plan_node.override is not None for plan_node in plan.nodes)
    body["policy_name"] = plan.policy_name
    return body
