"""The structural stage: the book plan's terms become graph edges.

Runs after extraction on planned ingests only. It harvests terms from
the plan's ``key_terms`` blocks, finds them in the kept chunks, and
stores ``Section``/``Concept`` entities plus ``MENTIONS`` and
``DEPENDS_ON`` relations. The graph policy applies exactly as the
extraction stage applies it. Every failure lands one line in the stage
error list; the ingest run never aborts. Its stored edges feed the
saturation report in ``pipeline.coverage``.
"""

from __future__ import annotations

from typing import Any, cast

from ...ingestion.strategies.textbook_gazetteer import harvest_definitions, harvest_terms
from ...ingestion.strategies.textbook_graph import ChunkRef, build_structural_graph
from ...ingestion.strategies.textbook_pack import strip_header
from ...ingestion.strategies.textbook_plan import TextbookPlan
from ...storage.graph_policy import graph_eligible_relations, graph_policy_mode
from ...utils.models import Relation
from ..ingest_cfg import _nested_dict
from ._facade import _ic
from .document import IngestDocument
from .sinks import IngestSink


def _chunk_refs(doc: IngestDocument, plan: TextbookPlan) -> list[ChunkRef]:
    """The kept chunks as graph refs, keyed by their toc path.

    The text is the chunk body without its toc path header, so terms
    and references match the flag-off body text, not the stored header.
    """
    node_by_path = {row.path_key: index for index, row in enumerate(plan.nodes)}
    refs: list[ChunkRef] = []
    for chunk in doc.chunks:
        toc_path = chunk.metadata.get("toc_path")
        if not isinstance(toc_path, list) or not toc_path:
            continue
        key = " / ".join(str(title) for title in toc_path)
        index = node_by_path.get(key)
        if index is None:
            continue
        refs.append(ChunkRef(str(chunk.chunk_id), index, strip_header(chunk.text, toc_path)))
    return refs


async def _stage_textbook_structure(
    ingest_sink: IngestSink,
    doc: IngestDocument,
    document_id: str,
    config: dict[str, Any],
    errors: list[str],
) -> tuple[str | None, list[Relation]]:
    """Harvest, link, and store the structural graph; return note and edges.

    The relations come back so the ingest-end saturation report can score
    the section graph without a second database read. The note is None,
    with an empty edge list, when there is no plan, no key_terms block,
    or no terms — an honest no-op, not a failure. Any exception appends
    one ``TextbookPlanError`` line and returns the same no-op pair, so
    ingest continues.
    """
    try:
        plan = doc.textbook_plan
        if plan is None:
            return None, []
        term_texts = [
            row.node.text for row in plan.nodes if row.role == "key_terms" and row.policy != "skip"
        ]
        terms = harvest_terms(term_texts)
        if not terms:
            return None, []
        graph = build_structural_graph(
            plan.title,
            document_id,
            plan,
            _chunk_refs(doc, plan),
            terms,
            gloss=harvest_definitions(term_texts),
        )
        entity_id_map = await ingest_sink.store_entities(graph.entities)
        relations = [
            relation.model_copy(
                update={
                    "source_entity_id": entity_id_map.get(
                        relation.source_entity_id, relation.source_entity_id
                    ),
                    "target_entity_id": entity_id_map.get(
                        relation.target_entity_id, relation.target_entity_id
                    ),
                }
            )
            for relation in graph.relations
        ]
        written = relations
        if graph_policy_mode(config) == "semantic_only":
            written = graph_eligible_relations(relations, _ic().ontology(config))
        if written:
            graph_cfg = _nested_dict(config, "graph")
            await ingest_sink.store_relations(
                written,
                model_version=cast("str | None", graph_cfg.get("model_version")),
                prompt_version=cast("str | None", graph_cfg.get("prompt_version")),
            )
        mentions = sum(1 for relation in relations if relation.relation_type == "MENTIONS")
        note = (
            f"textbook_plan: {graph.concepts} concepts, {mentions} mentions, "
            f"{graph.depends_on} builds-on links, {graph.forward_refs} forward references"
        )
        return note, relations
    except Exception as exc:
        errors.append(f"TextbookPlanError: {exc}")
        return None, []
