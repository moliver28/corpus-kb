"""The structural graph: sections, concepts, mentions, and builds-on links.

The gazetteer's term list meets the kept chunks. Every non-skip block
with chunks becomes a ``Section`` entity; every term found in a chunk
becomes a ``Concept`` entity, carrying its Key Terms definition when
the book defines it. One ``MENTIONS`` relation joins a section to each
term it uses, anchored at the first chunk that carries it. A
``DEPENDS_ON`` relation runs from a later deep section back to an
earlier deep section when two or more of the later section's terms
first appear there — the book order signal, capped and ranked. Storage
compares ``entity_type`` exactly, so the ontology spelling decides
which rows merge.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from uuid import uuid4

from corpus_kb.ingestion.strategies.textbook_gazetteer import find_terms, term_matcher
from corpus_kb.ingestion.strategies.textbook_plan import TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import SEPARATOR
from corpus_kb.utils.models import Entity, Relation

EXTRACTOR_ID = "textbook_plan"
MIN_SHARED_CONCEPTS = 2
MAX_DEPENDS_ON_PER_SECTION = 5
#: The ontology's declared spellings; storage compares entity_type exactly.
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


@dataclass
class _Section:
    """One block's accumulated terms and their chunk anchors."""

    index: int
    path: list[str]
    role: str
    policy: str
    start_page: int
    end_page: int
    term_chunks: dict[str, list[str]] = field(default_factory=dict)


def section_name(title: str, path: Sequence[str]) -> str:
    """The stored section name: the document title, then the toc path."""
    return f"{title} / {SEPARATOR.join(path)}"


def _sections_for(
    plan: TextbookPlan, chunks: Sequence[ChunkRef], pattern: re.Pattern[str]
) -> dict[int, _Section]:
    """Group the chunk refs by their plan block; skip unknown indexes."""
    sections: dict[int, _Section] = {}
    for ref in chunks:
        if not 0 <= ref.node < len(plan.nodes):
            continue
        row = plan.nodes[ref.node]
        section = sections.get(ref.node)
        if section is None:
            section = _Section(
                ref.node,
                list(row.path),
                row.role,
                row.policy,
                row.node.start_page,
                row.node.end_page,
            )
            sections[ref.node] = section
        for term in find_terms(pattern, ref.text):
            section.term_chunks.setdefault(term, []).append(ref.chunk_id)
    return sections


def build_structural_graph(
    title: str,
    document_id: str,
    plan: TextbookPlan,
    chunks: list[ChunkRef],
    terms: Sequence[str],
    definitions: Mapping[str, str] | None = None,
) -> StructuralGraph:
    """The plan's sections and concepts, linked by mention and order."""
    gloss = definitions or {}
    sections = _sections_for(plan, chunks, term_matcher(terms))
    ordered = [sections[index] for index in sorted(sections)]
    entities: list[Entity] = []
    id_by_section: dict[int, str] = {}
    id_by_term: dict[str, str] = {}
    for section in ordered:
        entity_id = str(uuid4())
        id_by_section[section.index] = entity_id
        entities.append(_section_entity(entity_id, title, document_id, section))
    concepts = sorted({term for section in ordered for term in section.term_chunks})
    for term in concepts:
        entity_id = str(uuid4())
        id_by_term[term] = entity_id
        entities.append(_concept_entity(entity_id, document_id, term, gloss.get(term)))
    relations: list[Relation] = []
    for section in ordered:
        for term in sorted(section.term_chunks):
            relations.append(
                _mention(section, id_by_section[section.index], id_by_term[term], term)
            )
    relations.extend(_depends_on(ordered, id_by_section))
    return StructuralGraph(
        entities=entities,
        relations=relations,
        concepts=len(concepts),
        depends_on=sum(1 for relation in relations if relation.relation_type == "DEPENDS_ON"),
        linked_sections=_linked_sections(ordered),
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
    chunk_ids = section.term_chunks[term]
    return Relation(
        relation_id=str(uuid4()),
        source_entity_id=section_id,
        target_entity_id=concept_id,
        relation_type="MENTIONS",
        weight=1.0,
        chunk_id=chunk_ids[0],
        confidence=1.0,
        extractor_id=EXTRACTOR_ID,
        metadata={"source": "textbook_plan", "chunks_with_term": len(chunk_ids)},
    )


def _depends_on(ordered: list[_Section], id_by_section: dict[int, str]) -> list[Relation]:
    """Builds-on edges: a later deep section to where its terms began.

    The first appearance of a term is the lowest deep node index that
    mentions it. Candidates rank by shared count, then earlier index;
    the per-section cap keeps the fan-out small.
    """
    first_by_term: dict[str, int] = {}
    for section in ordered:
        if section.policy != "deep":
            continue
        for term in section.term_chunks:
            first_by_term.setdefault(term, section.index)
    relations: list[Relation] = []
    for section in ordered:
        if section.policy != "deep":
            continue
        shared_by_earlier: dict[int, list[str]] = defaultdict(list)
        for term in section.term_chunks:
            first = first_by_term.get(term)
            if first is not None and first < section.index:
                shared_by_earlier[first].append(term)
        candidates = sorted(
            (
                earlier
                for earlier, terms in shared_by_earlier.items()
                if len(terms) >= MIN_SHARED_CONCEPTS
            ),
            key=lambda earlier: (-len(shared_by_earlier[earlier]), earlier),
        )
        for earlier in candidates[:MAX_DEPENDS_ON_PER_SECTION]:
            shared_terms = sorted(shared_by_earlier[earlier])
            relations.append(
                Relation(
                    relation_id=str(uuid4()),
                    source_entity_id=id_by_section[section.index],
                    target_entity_id=id_by_section[earlier],
                    relation_type="DEPENDS_ON",
                    weight=len(shared_terms) / len(section.term_chunks),
                    confidence=1.0,
                    extractor_id=EXTRACTOR_ID,
                    metadata={
                        "shared_concepts": len(shared_terms),
                        "concept_names": shared_terms[:MAX_CONCEPT_NAMES],
                        "signal": "first_mention_order",
                    },
                )
            )
    return relations


def _linked_sections(ordered: list[_Section]) -> int:
    """Sections that share at least one term with another section."""
    by_term: dict[str, list[int]] = defaultdict(list)
    for section in ordered:
        for term in section.term_chunks:
            by_term[term].append(section.index)
    return len({i for members in by_term.values() if len(members) > 1 for i in members})
