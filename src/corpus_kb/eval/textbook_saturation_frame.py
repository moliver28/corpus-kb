"""Frame preparation for the concept-saturation scoreboard.

The scoreboard's inputs, normalized: the concept universe (index
headwords + Key Terms + graph Concept nodes, one normalized key per
concept, provenance per source, Ruling 2 / AM-1104), the gloss-bearing
plan blocks per term (AM-1105), the chunk-to-block map, and the
MENTIONS anchors grouped by concept key. Everything here is pure and
deterministic; the rows that consume it live in the scoreboard module.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from corpus_kb.eval.textbook_index_reference import IndexReference, normalize_headword
from corpus_kb.eval.textbook_insight_eval import ChunkRow
from corpus_kb.ingestion.strategies.textbook_gazetteer import (
    harvest_definitions,
    harvest_terms,
)
from corpus_kb.ingestion.strategies.textbook_plan import TextbookPlan
from corpus_kb.ingestion.strategies.textbook_shares import RelationRow

__all__ = [
    "ConceptEntity",
    "UniverseRow",
    "build_universe",
    "chunk_blocks",
    "concept_rows",
    "coverage_by_block",
    "gloss_blocks",
    "is_symbol",
    "mention_chunk_ids",
    "mention_maps",
    "source_counts",
]

#: Bound on the raw spellings kept per universe concept.
MAX_CONCEPT_RAWS = 10


@dataclass(frozen=True)
class ConceptEntity:
    """One graph Concept entity: its id and stored name."""

    entity_id: str
    name: str


@dataclass
class UniverseRow:
    """One universe concept: which sources hold it, which raw spellings."""

    sources: list[str] = field(default_factory=list)
    raws: list[str] = field(default_factory=list)


def is_symbol(key: str) -> bool:
    """True when no harvest rule can produce the headword: no leading letter."""
    return not key[:1].isalpha()


def gloss_blocks(plan: TextbookPlan) -> dict[str, int]:
    """Term key to the first key_terms block that bears its gloss.

    Every key_terms block counts, skipped ones included: a gloss inside
    a skipped block is exactly the failure case the report must surface
    (AM-1105). Blocks run in plan order, so first-one-wins matches the
    gazetteer.
    """
    out: dict[str, int] = {}
    for index, node in enumerate(plan.nodes):
        if node.role != "key_terms":
            continue
        for term in harvest_definitions([node.node.text]):
            out.setdefault(normalize_headword(term), index)
    return out


def build_universe(
    plan: TextbookPlan | None,
    graph_names: Sequence[str],
    reference: IndexReference | None,
) -> dict[str, UniverseRow]:
    """The concept universe: index + Key Terms + graph, with provenance.

    One normalized key is one concept (Ruling 2); raw spellings from the
    index survive in ``raws`` so merges are never silent. Output is
    sorted by key.
    """
    universe: dict[str, UniverseRow] = {}

    def add(key: str, source: str, raw: str | None = None) -> None:
        row = universe.setdefault(key, UniverseRow())
        if source not in row.sources:
            row.sources.append(source)
        if raw is not None and raw not in row.raws:
            row.raws.append(raw)

    if reference is not None:
        for entry in reference.entries:
            add(entry.key, "index", entry.raws[0] if entry.raws else None)
    if plan is not None:
        texts = [node.node.text for node in plan.nodes if node.role == "key_terms"]
        for term in harvest_terms(texts):
            add(normalize_headword(term), "key_terms")
    for name in graph_names:
        add(normalize_headword(name), "graph")
    return {key: universe[key] for key in sorted(universe)}


def source_counts(universe: Mapping[str, UniverseRow]) -> dict[str, int]:
    """Universe concepts per source; a concept can carry several."""
    return {
        source: sum(1 for row in universe.values() if source in row.sources)
        for source in ("index", "key_terms", "graph")
    }


def chunk_blocks(plan: TextbookPlan, chunks: Sequence[ChunkRow]) -> dict[str, int]:
    """Chunk id to its plan block index, via the chunk's toc path."""
    index_by_path = {row.path_key: index for index, row in enumerate(plan.nodes)}
    out: dict[str, int] = {}
    for chunk in chunks:
        if chunk.path_key is None:
            continue
        index = index_by_path.get(chunk.path_key)
        if index is not None:
            out[chunk.chunk_id] = index
    return out


def mention_chunk_ids(
    relations: Sequence[RelationRow], name_by_entity: Mapping[str, str]
) -> dict[str, list[str]]:
    """MENTIONS edges grouped by concept key: the anchor chunk ids.

    A MENTIONS target outside the fetched Concept rows, or the same
    chunk twice, is skipped. First-seen order stays, which the relation
    read already ordered deterministically.
    """
    chunk_ids: dict[str, list[str]] = {}
    for relation in relations:
        if relation.relation_type != "MENTIONS" or relation.chunk_id is None:
            continue
        name = name_by_entity.get(relation.target_id)
        if name is None:
            continue
        key = normalize_headword(name)
        ids = chunk_ids.setdefault(key, [])
        if relation.chunk_id not in ids:
            ids.append(relation.chunk_id)
    return chunk_ids


def coverage_by_block(
    gloss: Mapping[str, int], universe: Mapping[str, UniverseRow]
) -> dict[int, list[str]]:
    """Encodable concepts grouped by their gloss block, keys sorted."""
    groups: dict[int, list[str]] = {}
    for key, block in gloss.items():
        if key in universe:
            groups.setdefault(block, []).append(key)
    return {block: sorted(keys) for block, keys in sorted(groups.items())}


def concept_rows(
    universe: Mapping[str, UniverseRow],
    gloss: Mapping[str, int],
    mention_blocks: Mapping[str, set[int]],
    plan: TextbookPlan | None,
    page_spans: Mapping[str, int] | None = None,
) -> list[dict[str, Any]]:
    """The per-concept audit rows, sorted by key, raws bounded.

    ``encoded`` and ``mentioned_outside_gloss`` stay None for concepts
    without a gloss block or without a plan; a None is never a zero.
    ``page_span`` rides along for index-sourced concepts (Ruling 2),
    None otherwise.
    """
    spans = page_spans or {}
    rows: list[dict[str, Any]] = []
    for key in sorted(universe):
        row = universe[key]
        block = gloss.get(key) if plan is not None else None
        encoded: bool | None = None
        mentioned: bool | None = None
        if plan is not None and block is not None:
            encoded = plan.nodes[block].policy != "skip"
            mentioned = bool(mention_blocks.get(key, set()) - {block})
        rows.append(
            {
                "key": key,
                "sources": sorted(row.sources),
                "raws": row.raws[:MAX_CONCEPT_RAWS],
                "gloss_block": block,
                "encoded": encoded,
                "mentioned_outside_gloss": mentioned,
                "page_span": spans.get(key),
            }
        )
    return rows


def mention_maps(
    relations: Sequence[RelationRow],
    name_by_entity: Mapping[str, str],
    block_map: Mapping[str, int],
    vectors_by_chunk: Mapping[str, Sequence[float]],
) -> tuple[dict[str, set[int]], dict[str, list[Sequence[float]]]]:
    """Concept -> mentioning blocks and concept -> mentioning vectors.

    Groups the MENTIONS anchors through ``mention_chunk_ids`` and the
    chunk-to-block map; a concept enters a map only when it holds at
    least one mapped block or vector.
    """
    by_key_blocks: dict[str, set[int]] = {}
    by_key_vectors: dict[str, list[Sequence[float]]] = {}
    for key, chunk_ids in mention_chunk_ids(relations, name_by_entity).items():
        blocks = {block_map[cid] for cid in chunk_ids if cid in block_map}
        if blocks:
            by_key_blocks[key] = blocks
        vectors = [vectors_by_chunk[cid] for cid in chunk_ids if cid in vectors_by_chunk]
        if vectors:
            by_key_vectors[key] = vectors
    return by_key_blocks, by_key_vectors
