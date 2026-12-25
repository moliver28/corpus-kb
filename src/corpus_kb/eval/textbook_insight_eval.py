"""Insight metrics for one stored textbook: counts, graph, boilerplate, probes.

Zeros without a plan, so both arms share one shape. Sections connect
through shared concepts and through builds-on edges whose target page
is before the source page; a breaking edge is counted, then dropped.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from itertools import combinations
from typing import Protocol

from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import SEPARATOR, strip_numbering

# Probe floors (block size, cut points) and boilerplate floors (count, share).
PROBE_MIN_CHARS = 1500
PROBE_KS = (5, 10)
BOILERPLATE_MIN_CHUNKS = 5
BOILERPLATE_MIN_SHARE = 0.03


class _Gateway(Protocol):
    def fetch(self, sql: str, *params: str) -> Awaitable[list[dict[str, object]]]: ...


Probe = Callable[[str, int], Awaitable[list["ProbeHit"]]]


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: str
    text: str
    page_start: int
    page_end: int
    path_key: str | None


@dataclass(frozen=True)
class RelationRow:
    source_id: str
    target_id: str
    relation_type: str
    chunk_id: str | None


@dataclass(frozen=True)
class InsightRows:
    chunks: list[ChunkRow]
    relations: list[RelationRow]


@dataclass(frozen=True)
class ProbeHit:
    chunk_id: str
    page_start: int
    page_end: int
    path_key: str | None


def probe_query(node: PlanNode) -> str | None:
    title = strip_numbering(node.node.title).strip()
    return title if len(title.split()) >= 2 else None


def _section_graph(
    rows: InsightRows, plan: TextbookPlan | None
) -> tuple[dict[str, set[str]], dict[str, str | None], dict[str, set[str]], int, dict[str, str]]:
    """The section graph: neighbors, paths, deep members, violations, anchors."""
    mentions: dict[str, set[str]] = defaultdict(set)
    by_concept: dict[str, set[str]] = defaultdict(set)
    depends: list[tuple[str, str]] = []
    chunk_paths = {chunk.chunk_id: chunk.path_key for chunk in rows.chunks}
    paths: dict[str, str | None] = {}
    anchors: dict[str, str] = {}
    keyed = plan.by_path() if plan is not None else {}
    for rel in rows.relations:
        if rel.chunk_id is not None and rel.chunk_id in chunk_paths:
            paths.setdefault(rel.source_id, chunk_paths[rel.chunk_id])
            paths.setdefault(rel.target_id, chunk_paths[rel.chunk_id])
        if rel.relation_type == "MENTIONS":
            mentions[rel.source_id].add(rel.target_id)
            by_concept[rel.target_id].add(rel.source_id)
            if rel.chunk_id is not None:
                anchors.setdefault(rel.chunk_id, rel.source_id)
        elif rel.relation_type == "DEPENDS_ON":
            depends.append((rel.source_id, rel.target_id))
    sections = sorted(set(mentions) | {side for edge in depends for side in edge})
    deep_sections: set[str] = set()
    pages: dict[str, int] = {}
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
    return neighbors, paths, deep_sections, violations, anchors


async def evaluate_insight(
    rows: InsightRows, plan: TextbookPlan | None, probe: Probe
) -> dict[str, float | int]:
    """The metric dict, in the plan's fixed key order."""
    keyed = plan.by_path() if plan is not None else {}
    shallow = 0
    for chunk in rows.chunks:
        row = keyed.get(chunk.path_key) if chunk.path_key is not None else None
        if row is not None and row.policy in ("shallow", "skip"):
            shallow += 1
    neighbors, paths, deep_sections, violations, anchors = _section_graph(rows, plan)
    seen: set[str] = set()
    largest = 0
    for start in neighbors:
        if start in seen:
            continue
        seen.add(start)
        queue = [start]
        size = 0
        while queue:
            size += 1
            fresh = set(neighbors[queue.pop()]) - seen
            seen |= fresh
            queue.extend(fresh)
        largest = max(largest, size)
    probe_count = hits5 = hits10 = 0
    related: list[int] = []
    if plan is not None:
        for node in plan.nodes:
            query = probe_query(node) if node.policy == "deep" else None
            if query is None or len(node.node.text) < PROBE_MIN_CHARS:
                continue
            probe_count += 1
            landed = {
                cut: [
                    hit
                    for hit in await probe(query, cut)
                    if hit.page_start <= node.node.end_page and hit.page_end >= node.node.start_page
                ]
                for cut in PROBE_KS
            }
            hits5 += bool(landed[5])
            hits10 += bool(landed[10])
            if landed[5]:
                first = landed[5][0]
                section = anchors.get(first.chunk_id)
                if section is None and first.path_key is not None:
                    section = next((s for s, p in paths.items() if p == first.path_key), None)
                if section is not None:
                    related.append(sum(1 for s in neighbors[section] if s in deep_sections))
    counts: dict[str, int] = defaultdict(int)
    split = [
        [" ".join(line.split()).casefold() for line in chunk.text.splitlines()]
        for chunk in rows.chunks
    ]
    for lines in split:
        counts.update({line: counts[line] + 1 for line in set(lines) if len(line) >= 12})
    floor = max(BOILERPLATE_MIN_CHUNKS, BOILERPLATE_MIN_SHARE * len(split))
    boiler = {line for line, count in counts.items() if count >= floor}
    boilerplate = sum(len(line) for lines in split for line in lines if line in boiler)
    total = sum(len(chunk.text) for chunk in rows.chunks)
    mention_rows = [r for r in rows.relations if r.relation_type == "MENTIONS"]
    linked = sum(1 for s in neighbors.values() if s) / len(neighbors) if neighbors else 0.0
    quantile = (
        statistics.quantiles(related, n=4, method="inclusive")[0]
        if len(related) > 1
        else float(statistics.median(related)) if related else 0.0
    )
    return {
        "chunks": len(rows.chunks),
        "chunk_chars": total,
        "deep_chunks": len(rows.chunks) - shallow,
        "shallow_chunks": shallow,
        "concepts": len({r.target_id for r in mention_rows}),
        "concept_mentions": len(mention_rows),
        "depends_on_edges": sum(1 for r in rows.relations if r.relation_type == "DEPENDS_ON"),
        "sections": len(neighbors),
        "linked_section_share": linked,
        "largest_component_share": (largest / len(deep_sections)) if deep_sections else 0.0,
        "builds_on_order_violations": violations,
        "boilerplate_char_share": (boilerplate / total) if total else 0.0,
        "probe_count": probe_count,
        "probe_hit_at_5": (hits5 / probe_count) if probe_count else 0.0,
        "probe_hit_at_10": (hits10 / probe_count) if probe_count else 0.0,
        "related_sections_median": float(statistics.median(related)) if related else 0.0,
        "related_sections_p25": quantile,
    }


_CHUNKS_SQL = (
    "SELECT chunk_id, text, metadata FROM chunks WHERE tenant_id = $1 AND doc_id = $2"
    " AND tombstoned_at IS NULL AND superseded_at IS NULL ORDER BY chunk_index"
)
_RELATIONS_SQL = (
    "SELECT r.relation_type, r.source_entity_id, r.target_entity_id, r.chunk_id"
    " FROM relations r JOIN chunks c ON r.chunk_id = c.chunk_id"
    " WHERE r.tenant_id = $1 AND c.doc_id = $2 ORDER BY r.relation_id"
)


def _row_chunk(row: dict[str, object]) -> ChunkRow:
    raw = row["metadata"]
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    meta = raw if isinstance(raw, dict) else {}
    path, start, end = (meta.get("toc_path"), meta.get("page_start"), meta.get("page_end"))
    return ChunkRow(
        str(row["chunk_id"]),
        str(row["text"]),
        start if isinstance(start, int) and not isinstance(start, bool) else 0,
        end if isinstance(end, int) and not isinstance(end, bool) else 0,
        SEPARATOR.join(str(part) for part in path) if isinstance(path, list) else None,
    )


async def load_insight_rows(gateway: _Gateway, tenant_id: str, document_id: str) -> InsightRows:
    """The document's chunk and relation rows, ordered, via two reads."""
    chunks = [_row_chunk(row) for row in await gateway.fetch(_CHUNKS_SQL, tenant_id, document_id)]
    relations = [
        RelationRow(
            str(r["source_entity_id"]),
            str(r["target_entity_id"]),
            str(r["relation_type"]),
            str(r["chunk_id"]) if r["chunk_id"] is not None else None,
        )
        for r in await gateway.fetch(_RELATIONS_SQL, tenant_id, document_id)
    ]
    return InsightRows(chunks, relations)
