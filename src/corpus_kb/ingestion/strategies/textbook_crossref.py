"""In-text cross references: the second ``DEPENDS_ON`` evidence lane.

The first-mention lane (``textbook_graph``) needs two shared terms; a
book also points with words: ``see Section 4.2``, ``in Chapter 3``,
``Appendix A``. Each reference names a numbering, and the numbering
maps to the first plan node whose title opens with that same number.
A reference to an earlier node is a backward pair — a ``DEPENDS_ON``
candidate on its own, no shared terms needed. A reference to a later
node is a forward count in the stats, never an edge. A number no node
carries is an unmapped count.

Two honesty guards keep the counts about real sentences. A match at
the start of a line is skipped: running heads, chapter openers, and
index entries sit on their own lines, and none of them is a sentence.
And a bare ``Section 4`` names the chapter, since books number
chapters at that level. Pure stdlib and deterministic: sorted targets,
distinct counts, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from corpus_kb.ingestion.strategies.textbook_toc import normalize_title

if TYPE_CHECKING:
    from corpus_kb.ingestion.strategies.textbook_graph import ChunkRef
    from corpus_kb.ingestion.strategies.textbook_plan import TextbookPlan

#: One reference: the word (chapter, section, appendix) plus its number.
REFERENCE = re.compile(r"(?i)\b(chapter|section|appendix)s?\s+(\d+(?:\.\d+)*|[a-z])\b")

_CHAPTER_TITLE = re.compile(r"(?i)^chapter\s+(\d+(?:\.\d+)*)")
_SECTION_TITLE = re.compile(r"^(\d+(?:\.\d+)*)\.?(?:\s|$)")
_APPENDIX_TITLE = re.compile(r"(?i)^appendix\s+([a-z])(?:\.|\s|$)")


@dataclass(frozen=True)
class Crossrefs:
    """What one book's cross-reference scan found.

    ``backward`` maps a source node to the sorted earlier nodes it
    points at — the ``DEPENDS_ON`` candidates. ``forward`` counts
    distinct references to later nodes; ``unmapped`` counts numberings
    no node carries. Both are stats, never edges.
    """

    backward: dict[int, tuple[int, ...]]
    forward: int
    unmapped: int


def _title_key(title: str) -> tuple[str, str] | None:
    """The (kind, number) a node title opens with, or None."""
    normalized = normalize_title(title)
    chapter = _CHAPTER_TITLE.match(normalized)
    if chapter is not None:
        return "chapter", chapter.group(1)
    appendix = _APPENDIX_TITLE.match(normalized)
    if appendix is not None:
        return "appendix", appendix.group(1).casefold()
    section = _SECTION_TITLE.match(normalized)
    return ("section", section.group(1)) if section is not None else None


def _reference_key(word: str, number: str) -> tuple[str, str]:
    """The map key one reference names; a bare ``Section 4`` names the chapter."""
    kind, number = word.casefold(), number.casefold()
    if kind == "section" and "." not in number:
        return "chapter", number
    return kind, number


def _numbering_index(plan: TextbookPlan) -> dict[tuple[str, str], int]:
    """The first node index per title numbering, in page order."""
    numbers: dict[tuple[str, str], int] = {}
    for index, row in enumerate(plan.nodes):
        key = _title_key(row.node.title)
        if key is not None and key not in numbers:
            numbers[key] = index
    return numbers


def _line_starts(body: str) -> set[int]:
    """The offsets where a line opens: zero and every post-newline spot."""
    starts = {0}
    for position, char in enumerate(body):
        if char == "\n":
            starts.add(position + 1)
    return starts


def scan_crossrefs(plan: TextbookPlan, chunks: Sequence[ChunkRef]) -> Crossrefs:
    """Scan kept chunk text for chapter, section, and appendix references.

    Chunks group by their plan node; the joined node text is scanned so
    a term split across a chunk edge still reads as one section. Each
    reference maps through the title numbering. Pair order and counts
    are stable, so the same book always yields the same Crossrefs.
    """
    numbers = _numbering_index(plan)
    texts: dict[int, list[str]] = {}
    for ref in chunks:
        if 0 <= ref.node < len(plan.nodes):
            texts.setdefault(ref.node, []).append(ref.text)
    backward: dict[int, set[int]] = {}
    forward: set[tuple[int, int]] = set()
    unmapped: set[tuple[str, str]] = set()
    for source in sorted(texts):
        body = "\n".join(texts[source])
        starts = _line_starts(body)
        for match in REFERENCE.finditer(body):
            if match.start() in starts:
                continue
            key = _reference_key(match.group(1), match.group(2))
            target = numbers.get(key)
            if target is None:
                unmapped.add(key)
            elif target != source:
                start = plan.nodes[source].node.start_page
                target_start = plan.nodes[target].node.start_page
                if target_start < start:
                    backward.setdefault(source, set()).add(target)
                elif target_start > start:
                    forward.add((source, target))
    pairs = {source: tuple(sorted(targets)) for source, targets in backward.items()}
    return Crossrefs(pairs, len(forward), len(unmapped))
