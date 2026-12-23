"""Merge gates over claim atoms (athena spec op 2) — pure functions.

Four gates, cheapest first, mirroring the W3 cascade's own shape:

  * Gate 0 — identity: equal ``statement_hash``. Content equality is a
    definition, not a correlated signal, so this gate needs no
    evidence (the min_signals floor governs evidence rules, not
    identity).
  * Gate 1 — cosine >= tau_dup (applied by the caller's clustering).
  * Gate 2 — structured compatibility: stance polarity must agree in
    the stance family; anchored-entity sets must be equal in the
    assertion family; temporal_change pairs only with temporal_change;
    numeric_claim pairs only with numeric_claim AND equal quantities.
    A high-cosine numeric pair with different quantities must never
    merge (cosine is blind to "20 percent" vs "50 percent").
  * Gate 3 — the locked NLI judge (caller-owned; never here). The
    one-time hypothesis-only bias probe (scripts/nli_hypothesis_bias_probe.py,
    issue #637) records the judge's ENTAIL rate on premise-free inputs; a
    rate of 10 percent or more marks this gate bias-suspect.

Contradictions are excluded a priori: pairs carrying an unresolved
``statement_conflicts`` flag are dropped before Gate 3. The cascade is
the ONE contradiction detector; this module only consumes its flags.

Representative rule (fixed lexicographic order): confidence desc, then
COALESCE(valid_at, observed_at) ASC, then statement_id ASC.
"""

from __future__ import annotations

import re
from typing import Any

from corpus_kb.storage.store_utils import entity_names
from corpus_kb.utils.stance import stance_words

Row = dict[str, Any]

STANCE_FAMILY = frozenset({"preference", "opinion", "sentiment_target"})
ASSERTION_FAMILY = frozenset({"fact_triple", "attribution"})

# Numeric-guard extraction: number plus optional unit, normalized. The
# template layer carries no stored quantities today, so the guard
# extracts them from the text deterministically at op time.
_QUANTITY_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:%|percent|dollars|euros|hours|days|weeks|months|years|times|points)?",
    re.IGNORECASE,
)


def quantities(text: str) -> list[str]:
    """Normalized quantity tokens (sorted); the multiset Gate 2 compares."""
    found: list[str] = []
    for match in _QUANTITY_RE.finditer(text.lower()):
        token = " ".join(match.group(0).split())
        token = token.replace(",", ".").replace("percent", "%").replace(" %", "%")
        found.append(token)
    return sorted(found)


def polarity(text: str) -> frozenset[str]:
    """The stance polarities present (the shared vocabulary, unchanged)."""
    return frozenset(stance_words(text))


def anchored_entities(row: Row) -> list[str]:
    """Sorted lowercased anchored entity names (the Gate 2b set)."""
    return sorted(name.lower() for name in entity_names(row.get("entities")))


def _family(template_id: str) -> str | None:
    if template_id in STANCE_FAMILY:
        return "stance"
    if template_id in ASSERTION_FAMILY:
        return "assertion"
    return None


def pair_compatible(a: Row, b: Row) -> bool:
    """Gate 2: structured compatibility for one candidate pair."""
    template_a = str(a.get("template_id", ""))
    template_b = str(b.get("template_id", ""))
    if template_a == template_b:
        if template_a == "numeric_claim":
            return quantities(str(a.get("text", ""))) == quantities(str(b.get("text", "")))
        if template_a in ASSERTION_FAMILY:
            return anchored_entities(a) == anchored_entities(b)
        if template_a in STANCE_FAMILY:
            return polarity(str(a.get("text", ""))) == polarity(str(b.get("text", "")))
        return True
    family_a = _family(template_a)
    family_b = _family(template_b)
    if family_a is None or family_a != family_b:
        return False
    if family_a == "stance":
        return polarity(str(a.get("text", ""))) == polarity(str(b.get("text", "")))
    return anchored_entities(a) == anchored_entities(b)


def _instant_text(row: Row) -> str:
    """COALESCE(valid_at, observed_at) as comparable ISO text (bi-temporal
    primacy: the original assertion survives; None sorts first)."""
    valid = row.get("valid_at")
    observed = row.get("observed_at")
    value = valid if valid is not None else observed
    return value.isoformat() if value is not None else ""


def representative_key(row: Row) -> tuple[float, str, str]:
    """The deterministic representative sort key (confidence DESC, then
    claim instant ASC, then statement_id ASC)."""
    confidence = float(row.get("confidence") or 0.0)
    return (-confidence, _instant_text(row), str(row.get("statement_id", "")))


def choose_representative(rows: list[Row]) -> Row:
    """The surviving row of one equivalence group (deterministic)."""
    return min(rows, key=representative_key)


def connected_components(size: int, edges: list[tuple[int, int]]) -> list[set[int]]:
    """Union-find components over approved pair indices (given order)."""
    parent = list(range(size))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for left, right in edges:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[max(root_left, root_right)] = min(root_left, root_right)
    groups: dict[int, set[int]] = {}
    for node in range(size):
        groups.setdefault(find(node), set()).add(node)
    return [groups[root] for root in sorted(groups)]


def closure_ok(component: set[int], approved: set[frozenset[int]]) -> bool:
    """Non-transitivity guard: every pair inside one component must be an
    approved pair. NLI verdicts are not transitive; components that
    fail the check drop to the report instead of merging on chains."""
    members = sorted(component)
    for i, left in enumerate(members):
        for right in members[i + 1 :]:
            if frozenset((left, right)) not in approved:
                return False
    return True
