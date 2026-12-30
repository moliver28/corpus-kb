"""Mention-incidence v2 for the minimum cover (AM-24).

The cover's incidence matrix: a block covers a concept when the shared
frozen matcher finds the concept key word-bounded in the block's text.
The concept set stays the encodable gloss frame; only the matrix
re-derives, so the greedy, counting bound, and Chvatal band carry over
unchanged. The matcher is the frozen snapshot (AM-24b matcher law), so
pipeline matcher changes cannot drift the measure.
"""

from __future__ import annotations

from collections.abc import Mapping

from corpus_kb.eval.textbook_keyterms_freeze import find_terms, term_matcher
from corpus_kb.eval.textbook_saturation_frame import TextbookPlan, UniverseRow

__all__ = ["COVER_INELIGIBLE_ROLES", "coverage_by_mention"]

#: Roles that never count as cover blocks (AM-24a): the index mentions
#: every headword, so a naive mention-incidence cover would collapse.
COVER_INELIGIBLE_ROLES = frozenset({"index", "front_matter", "appendix"})


def coverage_by_mention(
    plan: TextbookPlan,
    gloss: Mapping[str, int],
    universe: Mapping[str, UniverseRow],
    ineligible: frozenset[str] = COVER_INELIGIBLE_ROLES,
) -> dict[int, list[str]]:
    """Encodable concepts grouped by the eligible blocks that mention them.

    A block covers a concept when the shared frozen matcher finds the
    concept key in the block's text. Index, front-matter, and appendix
    blocks are ineligible (AM-24a); skipped blocks never cover.
    """
    keys = sorted(key for key in gloss if key in universe)
    if not keys:
        return {}
    matcher = term_matcher(keys)
    groups: dict[int, list[str]] = {block: [] for block in range(len(plan.nodes))}
    for index, node in enumerate(plan.nodes):
        if node.policy == "skip" or node.role in ineligible:
            continue
        found = set(find_terms(matcher, node.node.text))
        for key in sorted(found & set(keys)):
            groups[index].extend([key])
    return {block: sorted(items) for block, items in sorted(groups.items()) if items}
