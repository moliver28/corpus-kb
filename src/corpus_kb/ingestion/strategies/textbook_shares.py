"""Shared textbook share math: section graph, components, boilerplate.

One home for the numbers both the eval loader and the ingest-end
saturation report read (one operation, one handler, many surfaces):
the section graph build, the component counts, and the boilerplate
share. ``textbook_graph`` owns the edge build at ingest; this module
owns the share math over any stored-or-built edge list, so the eval and
the envelope cannot drift apart. The functions moved here from
``eval.textbook_insight_eval`` in the 2026-12-26 saturation round.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any, Protocol

from corpus_kb.ingestion.strategies.textbook_plan import TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import SEPARATOR

BOILERPLATE_MIN_CHUNKS = 5
BOILERPLATE_MIN_SHARE = 0.03


@dataclass(frozen=True)
class RelationRow:
    """One stored-or-built relation as the share math reads it."""

    source_id: str
    target_id: str
    relation_type: str
    chunk_id: str | None


class _ChunkPathRow(Protocol):
    """A chunk row the graph math reads: id plus toc path key."""

    @property
    def chunk_id(self) -> str: ...

    @property
    def path_key(self) -> str | None: ...


def chunk_path_key(toc_path: Any) -> str | None:
    """The toc path list as one path string; None when it is not a list."""
    if isinstance(toc_path, list) and toc_path:
        return SEPARATOR.join(str(part) for part in toc_path)
    return None


def _scan_relations(
    chunks: Sequence[_ChunkPathRow], relations: Sequence[RelationRow]
) -> tuple[
    dict[str, set[str]],
    dict[str, set[str]],
    list[tuple[str, str]],
    dict[str, str | None],
    dict[str, str],
]:
    """Mentions, co-mentions, depends edges, section paths, and anchors."""
    mentions: dict[str, set[str]] = defaultdict(set)
    by_concept: dict[str, set[str]] = defaultdict(set)
    depends: list[tuple[str, str]] = []
    chunk_paths = {chunk.chunk_id: chunk.path_key for chunk in chunks}
    paths: dict[str, str | None] = {}
    anchors: dict[str, str] = {}
    for rel in relations:
        if rel.chunk_id is not None and rel.chunk_id in chunk_paths:
            paths.setdefault(rel.source_id, chunk_paths[rel.chunk_id])
            # A DEPENDS_ON anchor is the source's chunk; it must not label the target.
            if rel.relation_type != "DEPENDS_ON":
                paths.setdefault(rel.target_id, chunk_paths[rel.chunk_id])
        if rel.relation_type == "MENTIONS":
            mentions[rel.source_id].add(rel.target_id)
            by_concept[rel.target_id].add(rel.source_id)
            if rel.chunk_id is not None:
                anchors.setdefault(rel.chunk_id, rel.source_id)
        elif rel.relation_type == "DEPENDS_ON":
            depends.append((rel.source_id, rel.target_id))
    return mentions, by_concept, depends, paths, anchors


def section_graph(
    chunks: Sequence[_ChunkPathRow],
    relations: Sequence[RelationRow],
    plan: TextbookPlan | None = None,
) -> tuple[dict[str, set[str]], set[str], int, float, dict[str, str | None], dict[str, str]]:
    """Neighbors, deep members, violations, linked share, paths, anchors."""
    mentions, by_concept, depends, paths, anchors = _scan_relations(chunks, relations)
    sections = sorted(set(mentions) | {side for edge in depends for side in edge})
    keyed = plan.by_path() if plan is not None else {}
    pages: dict[str, int] = {}
    deep_sections: set[str] = set()
    for section in sections:
        path = paths.get(section)
        row = keyed.get(path) if path is not None else None
        if row is not None:
            pages[section] = row.node.start_page
            if row.policy == "deep":
                deep_sections.add(section)
    neighbors: dict[str, set[str]] = {section: set() for section in sections}
    for sources in by_concept.values():
        for left, right in combinations(sorted(sources), 2):
            neighbors[left].add(right)
            neighbors[right].add(left)
    violations = 0
    for source, target in depends:
        source_page = pages.get(source)
        target_page = pages.get(target)
        if source_page is not None and target_page is not None and target_page >= source_page:
            violations += 1
            continue
        neighbors[source].add(target)
        neighbors[target].add(source)
    linked = sum(1 for s in neighbors.values() if s) / len(neighbors) if neighbors else 0.0
    return neighbors, deep_sections, violations, linked, paths, anchors


def _component_sizes(neighbors: dict[str, set[str]]) -> list[int]:
    """Every connected component's node count, one entry per component."""
    seen: set[str] = set()
    sizes: list[int] = []
    for start in neighbors:
        if start in seen:
            continue
        seen.add(start)
        queue, size = [start], 0
        while queue:
            size += 1
            fresh = set(neighbors[queue.pop()]) - seen
            seen |= fresh
            queue.extend(fresh)
        sizes.append(size)
    return sizes


def largest_component(neighbors: dict[str, set[str]]) -> int:
    """The biggest connected component's node count (0 on an empty graph)."""
    return max(_component_sizes(neighbors), default=0)


def component_count(neighbors: dict[str, set[str]]) -> int:
    """How many connected components the section graph holds."""
    return len(_component_sizes(neighbors))


def boilerplate_share(chunks: Sequence[Any]) -> float:
    """The share of chunk text on lines many chunks repeat."""
    split = [
        [" ".join(line.split()).casefold() for line in chunk.text.splitlines()] for chunk in chunks
    ]
    counts: dict[str, int] = defaultdict(int)
    for lines in split:
        counts.update({line: counts[line] + 1 for line in set(lines) if len(line) >= 12})
    floor = max(BOILERPLATE_MIN_CHUNKS, BOILERPLATE_MIN_SHARE * len(chunks))
    boiler = {line for line, count in counts.items() if count >= floor}
    chars = sum(len(chunk.text) for chunk in chunks)
    hit = sum(len(line) for lines in split for line in lines if line in boiler)
    return hit / chars if chars else 0.0
