"""Query-time wiring for the textbook graph walk.

Active when ``textbook.plan_enabled`` is on and a fused candidate's
document carries a non-empty section graph. Anything else — flag off,
no rows, no graph, a gateway error — returns the rows untouched, in
the same order, as the same objects. No new envelope key and no new
config key: the boost reorders and rescores the rows the search
already returns, and every failure degrades to the untouched list.

Per document with a graph: the chunk rows' ``heading_path`` names
their section (the full ToC path), the graph loads through the
gateway, and one walk spreads seed mass over mentions and
``DEPENDS_ON`` prerequisites (see :mod:`textbook_ppr`). Boosted rows
sort by score descending with the section id, then the fused position
as the final deterministic tiebreak.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from corpus_kb.research.textbook_ppr import SectionGraph, boost
from corpus_kb.storage.gateway import as_gateway


def _plan_enabled(config: dict[str, Any] | None) -> bool:
    """The one activation key, read honestly from the resolved config."""
    textbook = (config or {}).get("textbook")
    return isinstance(textbook, dict) and bool(textbook.get("plan_enabled"))


def _metadata_map(raw: Any) -> dict[str, Any]:
    """Entity metadata as a dict, whatever the driver returned."""
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return raw if isinstance(raw, dict) else {}


async def _load_graph(
    gateway: Any, tenant_id: str, document_id: str
) -> tuple[SectionGraph, dict[str, str]] | None:
    """One document's section graph plus its path-to-id map, or None.

    Sections come from the entities table (``source_document_id``),
    and both edge families ride the source entity back to the same
    document. An empty section set means no walk is possible.
    """
    entity_rows = await gateway.fetch(
        "SELECT entity_id, entity_type, metadata FROM entities"
        " WHERE tenant_id = $1 AND source_document_id = $2 ORDER BY entity_id",
        tenant_id,
        document_id,
    )
    sections: list[str] = []
    id_by_path: dict[str, str] = {}
    for row in entity_rows:
        if str(row["entity_type"]) != "Section":
            continue
        entity_id = str(row["entity_id"])
        sections.append(entity_id)
        toc_path = _metadata_map(row["metadata"]).get("toc_path")
        if isinstance(toc_path, list):
            id_by_path[" / ".join(str(part) for part in toc_path)] = entity_id
    if not sections:
        return None
    relation_rows = await gateway.fetch(
        "SELECT r.relation_type AS relation_type, r.source_entity_id AS source_entity_id,"
        " r.target_entity_id AS target_entity_id FROM relations r"
        " JOIN entities e ON r.source_entity_id = e.entity_id"
        " WHERE r.tenant_id = $1 AND e.source_document_id = $2"
        " AND r.relation_type IN ('MENTIONS', 'DEPENDS_ON') ORDER BY r.relation_id",
        tenant_id,
        document_id,
    )
    mentions: list[tuple[str, str]] = []
    depends: list[tuple[str, str]] = []
    for row in relation_rows:
        pair = (str(row["source_entity_id"]), str(row["target_entity_id"]))
        if str(row["relation_type"]) == "MENTIONS":
            mentions.append(pair)
        else:
            depends.append(pair)
    graph = SectionGraph(
        sections=tuple(sorted(sections)),
        mentions=tuple(sorted(mentions)),
        depends=tuple(sorted(depends)),
    )
    return graph, id_by_path


def _section_paths(rows: Sequence[Any]) -> list[str | None]:
    """Each row's full ToC path as the stored section path string."""
    paths: list[str | None] = []
    for row in rows:
        heading = getattr(row, "heading_path", None)
        paths.append(" / ".join(str(part) for part in heading) if heading else None)
    return paths


async def boost_results(
    pool: Any,
    config: dict[str, Any] | None,
    results: Sequence[Any],
    tenant_id: str,
) -> list[Any]:
    """Boost fused search rows with the section graph walk, when armed.

    Flag off or no rows returns the same rows in the same order. Each
    document group with a non-empty graph gets one walk; groups without
    one keep their rows at their fused scores. Boosted rows sort by
    score descending, then section id, then fused position. Any error
    degrades to the untouched rows — the search never fails here.
    """
    if not _plan_enabled(config) or not results:
        return list(results)
    try:
        return await _boost(pool, results, tenant_id)
    except Exception:
        return list(results)


def _row_document(row: Any) -> str:
    """The row's document id, whatever field the caller's row shape names.

    The handler's rows carry ``doc_id``; the storage row shape carries
    ``document_id``. A row with neither groups under the empty key and
    is read without a graph.
    """
    doc = getattr(row, "doc_id", None)
    doc = getattr(row, "document_id", None) if doc is None else doc
    return str(doc) if doc is not None else ""


async def _boost(pool: Any, results: Sequence[Any], tenant_id: str) -> list[Any]:
    gateway = pool if hasattr(pool, "fetch") else as_gateway(pool)
    groups: dict[str, list[Any]] = defaultdict(list)
    for row in results:
        groups[_row_document(row)].append(row)
    decorated: list[tuple[float, str, int, Any]] = []
    boosted_any = False
    for document_id, rows in groups.items():
        loaded = await _load_graph(gateway, tenant_id, document_id)
        if loaded is None:
            for position, row in enumerate(rows):
                decorated.append((float(row.score), "", position, row))
            continue
        graph, id_by_path = loaded
        paths = _section_paths(rows)
        fused = [(path, float(row.score)) for path, row in zip(paths, rows, strict=True)]
        scores = boost(fused, graph, id_by_path)
        boosted_any = True
        for position, (row, path, score) in enumerate(zip(rows, paths, scores, strict=True)):
            section = id_by_path.get(path, "") if path is not None else ""
            decorated.append((score, section, position, row))
    if not boosted_any:
        return list(results)
    decorated.sort(key=lambda item: (-item[0], item[1], item[2]))
    ordered = [row for _score, _section, _position, row in decorated]
    for score, _section, _position, row in decorated:
        row.score = score
    return ordered
