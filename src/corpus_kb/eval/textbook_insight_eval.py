"""Insight metrics for one stored textbook: counts, graph, boilerplate, probes."""

import json
import statistics
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_shares import (
    RelationRow,
    boilerplate_share,
    largest_component,
    section_graph,
)
from corpus_kb.ingestion.strategies.textbook_toc import SEPARATOR, strip_numbering

PROBE_MIN_CHARS = 1500
PROBE_KS = (5, 10)


Probe = Callable[[str, int], Awaitable[list["ProbeHit"]]]


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: str
    text: str
    page_start: int
    page_end: int
    path_key: str | None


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


async def _probe_block(plan, probe, neighbors, deep_sections, paths, anchors):
    probe_count = hits5 = hits10 = 0
    related: list[int] = []
    if plan is None:
        return probe_count, hits5, hits10, related
    for node in plan.nodes:
        query = probe_query(node) if node.policy == "deep" else None
        if query is None or len(node.node.text) < PROBE_MIN_CHARS:
            continue
        probe_count += 1
        start, end = node.node.start_page, node.node.end_page
        landed = {
            cut: [h for h in await probe(query, cut) if h.page_start <= end and h.page_end >= start]
            for cut in PROBE_KS
        }
        hits5 += bool(landed[5])
        hits10 += bool(landed[10])
        if landed[5]:
            hit = landed[5][0]
            section = anchors.get(hit.chunk_id)
            if section is None and hit.path_key is not None:
                section = next((s for s, p in paths.items() if p == hit.path_key), None)
            if section is not None:
                related.append(sum(1 for s in neighbors[section] if s in deep_sections))
    return probe_count, hits5, hits10, related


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
    neighbors, deep_sections, violations, linked, paths, anchors = section_graph(
        rows.chunks, rows.relations, plan
    )
    largest = largest_component(neighbors)
    probe_count, hits5, hits10, related = await _probe_block(
        plan, probe, neighbors, deep_sections, paths, anchors
    )
    mention_rows = [r for r in rows.relations if r.relation_type == "MENTIONS"]
    total = sum(len(chunk.text) for chunk in rows.chunks)
    quantile = sorted(related)[int(0.25 * (len(related) - 1))] if related else 0.0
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
        "boilerplate_char_share": boilerplate_share(rows.chunks),
        "probe_count": probe_count,
        "probe_hit_at_5": (hits5 / probe_count) if probe_count else 0.0,
        "probe_hit_at_10": (hits10 / probe_count) if probe_count else 0.0,
        "related_sections_median": float(statistics.median(related)) if related else 0.0,
        "related_sections_p25": quantile,
    }


def _row_chunk(row):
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


async def load_insight_rows(gateway, tenant_id, document_id):
    """The document's chunk and relation rows, ordered, via two reads."""
    chunks_sql = (
        "SELECT chunk_id, text, metadata FROM chunks WHERE tenant_id = $1 AND doc_id = $2"
        " AND tombstoned_at IS NULL AND superseded_at IS NULL ORDER BY chunk_index"
    )
    relations_sql = (
        "SELECT r.relation_type, r.source_entity_id, r.target_entity_id, r.chunk_id"
        " FROM relations r JOIN chunks c ON r.chunk_id = c.chunk_id"
        " WHERE r.tenant_id = $1 AND c.doc_id = $2 ORDER BY r.relation_id"
    )
    chunks = [_row_chunk(row) for row in await gateway.fetch(chunks_sql, tenant_id, document_id)]
    relations = [
        RelationRow(
            str(r["source_entity_id"]),
            str(r["target_entity_id"]),
            str(r["relation_type"]),
            str(r["chunk_id"]) if r["chunk_id"] is not None else None,
        )
        for r in await gateway.fetch(relations_sql, tenant_id, document_id)
    ]
    return InsightRows(chunks, relations)
