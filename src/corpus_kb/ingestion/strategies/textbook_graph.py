"""The structural graph: sections, concepts, mentions, and builds-on links.

Every non-skip block with chunks becomes a ``Section`` entity; every term
found in a chunk becomes a ``Concept`` with its Key Terms gloss when set.
``MENTIONS`` joins a section to each term; ``DEPENDS_ON`` runs from a
later deep section back to earlier ones by cross reference and first
mention, capped and ranked. The ontology spelling decides row merges.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from uuid import uuid4

from corpus_kb.ingestion.strategies.textbook_crossref import Crossrefs, scan_crossrefs
from corpus_kb.ingestion.strategies.textbook_gazetteer import find_terms, term_matcher
from corpus_kb.ingestion.strategies.textbook_plan import TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import SEPARATOR
from corpus_kb.utils.models import Entity, Relation

EXTRACTOR_ID = "textbook_plan"
MIN_SHARED_CONCEPTS = 2
MAX_DEPENDS_ON_PER_SECTION = 5
SECTION_TYPE = "Section"
CONCEPT_TYPE = "Concept"
MAX_CONCEPT_NAMES = 10


@dataclass(frozen=True)
class ChunkRef:
    """One kept chunk: its id, its plan node index, and its text."""

    chunk_id: str
    node: int
    text: str


@dataclass
class StructuralGraph:
    """What the structural stage built for one document."""

    entities: list[Entity]
    relations: list[Relation]
    concepts: int
    depends_on: int
    linked_sections: int
    forward_refs: int = 0


@dataclass
class _Section:
    """One block's accumulated terms, chunk anchors, and first chunk."""

    index: int
    path: list[str]
    role: str
    policy: str
    start_page: int
    end_page: int
    term_chunks: dict[str, list[str]] = field(default_factory=dict)
    chunks: list[str] = field(default_factory=list)


def section_name(title: str, path: Sequence[str]) -> str:
    """The stored section name: the document title, then the toc path."""
    return f"{title} / {SEPARATOR.join(path)}"


def _sections_for(
    plan: TextbookPlan, chunks: Sequence[ChunkRef], pattern: re.Pattern[str]
) -> dict[int, _Section]:
    """Group the chunk refs by their plan block; skip unknown indexes."""
    sections: dict[int, _Section] = {}
    for ref in chunks:
        if 0 <= ref.node < len(plan.nodes):
            section = sections.get(ref.node)
            if section is None:
                row = plan.nodes[ref.node]
                sections[ref.node] = section = _Section(
                    ref.node,
                    list(row.path),
                    row.role,
                    row.policy,
                    row.node.start_page,
                    row.node.end_page,
                )
            section.chunks.append(ref.chunk_id)
            for term in find_terms(pattern, ref.text):
                section.term_chunks.setdefault(term, []).append(ref.chunk_id)
    return sections


def build_structural_graph(
    title: str,
    document_id: str,
    plan: TextbookPlan,
    chunks: list[ChunkRef],
    terms: Sequence[str],
    gloss: Mapping[str, str] | None = None,
) -> StructuralGraph:
    """The plan's sections and concepts, linked by mention and order."""
    sections = _sections_for(plan, chunks, term_matcher(terms))
    ordered = [sections[index] for index in sorted(sections)]
    crossrefs = scan_crossrefs(plan, chunks)
    entities: list[Entity] = []
    id_by_section: dict[int, str] = {}
    id_by_term: dict[str, str] = {}
    for section in ordered:
        id_by_section[section.index] = entity_id = str(uuid4())
        entities.append(_section_entity(entity_id, title, document_id, section))
    concepts = sorted({term for section in ordered for term in section.term_chunks})
    for term in concepts:
        id_by_term[term] = entity_id = str(uuid4())
        entities.append(_concept_entity(entity_id, document_id, term, (gloss or {}).get(term)))
    relations: list[Relation] = []
    for section in ordered:
        sid = id_by_section[section.index]
        for term in sorted(section.term_chunks):
            relations.append(_mention(section, sid, id_by_term[term], term))
    relations.extend(_depends_on(ordered, id_by_section, crossrefs))
    return StructuralGraph(
        entities=entities,
        relations=relations,
        concepts=len(concepts),
        depends_on=sum(1 for relation in relations if relation.relation_type == "DEPENDS_ON"),
        linked_sections=_linked_sections(ordered),
        forward_refs=crossrefs.forward,
    )


def _section_entity(entity_id: str, title: str, document_id: str, section: _Section) -> Entity:
    """One ``Section`` entity with its plan provenance."""
    return Entity(
        entity_id=entity_id,
        name=section_name(title, section.path),
        entity_type=SECTION_TYPE,
        source_type="text",
        source_document_id=document_id,
        confidence=1.0,
        extractor_id=EXTRACTOR_ID,
        metadata={
            "toc_path": list(section.path),
            "role": section.role,
            "start_page": section.start_page,
            "end_page": section.end_page,
        },
    )


def _concept_entity(entity_id: str, document_id: str, term: str, definition: str | None) -> Entity:
    """One ``Concept`` entity for a term; its gloss rides the metadata."""
    return Entity(
        entity_id=entity_id,
        name=term,
        entity_type=CONCEPT_TYPE,
        source_type="text",
        source_document_id=document_id,
        confidence=1.0,
        extractor_id=EXTRACTOR_ID,
        metadata={"definition": definition} if definition else {},
    )


def _mention(section: _Section, section_id: str, concept_id: str, term: str) -> Relation:
    """One ``MENTIONS`` edge, anchored at the section's first term chunk."""
    return Relation(
        relation_id=str(uuid4()),
        source_entity_id=section_id,
        target_entity_id=concept_id,
        relation_type="MENTIONS",
        weight=1.0,
        chunk_id=section.term_chunks[term][0],
        confidence=1.0,
        extractor_id=EXTRACTOR_ID,
        metadata={"source": "textbook_plan", "chunks_with_term": len(section.term_chunks[term])},
    )


def _depends_on(
    ordered: list[_Section], id_by_section: dict[int, str], crossrefs: Crossrefs
) -> list[Relation]:
    """Builds-on edges: backward cross references first, then shared terms.

    A cross-reference pair qualifies on its own; a co-mention pair needs
    ``MIN_SHARED_CONCEPTS`` shared terms. Cross references rank ahead,
    then shared count, then the earlier index. Both ends stay deep.
    """
    deep = {section.index for section in ordered if section.policy == "deep"}
    first_by_term: dict[str, int] = {}
    for section in ordered:
        if section.index in deep:
            for term in section.term_chunks:
                first_by_term.setdefault(term, section.index)
    relations: list[Relation] = []
    for section in ordered:
        if section.index not in deep:
            continue
        shared: dict[int, list[str]] = defaultdict(list)
        for term in section.term_chunks:
            first = first_by_term.get(term)
            if first is not None and first < section.index:
                shared[first].append(term)
        refs = crossrefs.backward.get(section.index, ())
        entries = {one: (True, []) for one in refs if one in deep}
        for earlier, terms in shared.items():
            if len(terms) >= MIN_SHARED_CONCEPTS and earlier in deep:
                cross, found = entries.get(earlier, (False, []))
                entries[earlier] = (cross, sorted({*found, *terms}))
        ranked = sorted(entries, key=lambda one: (not entries[one][0], -len(entries[one][1]), one))
        for prev in ranked[:MAX_DEPENDS_ON_PER_SECTION]:
            cross, terms = entries[prev]
            edge = _depends_edge(
                section, id_by_section[section.index], id_by_section[prev], terms, cross
            )
            relations.append(edge)
    return relations


def _depends_edge(
    section: _Section, source_id: str, target_id: str, shared_terms: list[str], crossref: bool
) -> Relation:
    """One ``DEPENDS_ON`` edge anchored at the section's first chunk."""
    return Relation(
        relation_id=str(uuid4()),
        source_entity_id=source_id,
        target_entity_id=target_id,
        relation_type="DEPENDS_ON",
        weight=1.0 if crossref else len(shared_terms) / len(section.term_chunks),
        chunk_id=section.chunks[0],
        confidence=1.0,
        extractor_id=EXTRACTOR_ID,
        metadata={
            "shared_concepts": len(shared_terms),
            "concept_names": shared_terms[:MAX_CONCEPT_NAMES],
            "signal": "cross_reference" if crossref else "first_mention_order",
        },
    )


def _linked_sections(ordered: list[_Section]) -> int:
    """Sections that share at least one term with another section."""
    by_term: dict[str, list[int]] = defaultdict(list)
    for section in ordered:
        by_term.update((t, [*by_term[t], section.index]) for t in section.term_chunks)
    return len({i for members in by_term.values() if len(members) > 1 for i in members})
