"""Seven labeling functions vote a role for each textbook block.

The votes go through ``aggregate_signals``, the repo's approved
weak-supervision aggregator. A cell holds a ``ROLE_INDEX`` value or
``MISSING``. Lexicons match on the normalized, casefolded title.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from corpus_kb.coding.aggregation import MISSING, WeakSupervisionResult, aggregate_signals
from corpus_kb.ingestion.strategies.textbook_toc import ROLE_INDEX, ROLES, TocNode, normalize_title

ROLE_MIN_SIGNALS = 3
N_SIGNALS = 7

# title_exact lexicons, pipe-separated. An empty string row means "none";
# concept has no lexicon rows anywhere (it comes from numbering instead).
_EXACT = {
    "concept": "",
    "summary": "summary|chapter summary|section summary|key concepts and summary",
    "key_terms": "key terms|glossary|vocabulary|terminology",
    "exercises": (
        "review questions|critical thinking questions|visual connection questions|review|"
        "practice|exercises|problems|solutions|answers|answer key"
    ),
    "references": "references|footnotes|bibliography|works cited|further reading|literature cited",
    "index": "index|subject index|name index",
    "front_matter": "preface|foreword|acknowledgments|acknowledgements|dedication|contents",
    "appendix": "",
}
_STARTS = {
    "concept": "",
    "summary": "summary|key takeaways|recap|chapter review",
    "key_terms": "key terms|glossary",
    "exercises": (
        "review questions|critical thinking|visual connection|practice|exercises|problems|"
        "solutions|answers|answer key|homework|bringing it together|end of chapter exercises|"
        "self check"
    ),
    "references": "references|footnotes|bibliography|works cited|further reading|literature cited",
    "index": "index",
    "front_matter": (
        "about openstax|about our team|about the authors|preface|foreword|acknowledg|dedication"
    ),
    "appendix": "appendix",
}
_KEYWORDS = {
    "concept": "",
    "summary": "summary|recap",
    "key_terms": "glossary|key terms|vocabulary|terminology",
    "exercises": (
        "question|questions|exercise|exercises|problem|problems|quiz|test|tests|practice|"
        "homework|solution|solutions|answer|answers"
    ),
    "references": "reference|references|bibliography|citation|citations|footnote|footnotes",
    "index": "index",
    "front_matter": "preface|foreword|acknowledgments",
    "appendix": "appendix|appendices",
}

_EXACT_SETS = {role: frozenset(w for w in words.split("|") if w) for role, words in _EXACT.items()}
_START_SETS = {role: tuple(w for w in words.split("|") if w) for role, words in _STARTS.items()}
_KEYWORD_SETS = {
    role: frozenset(w for w in words.split("|") if w) for role, words in _KEYWORDS.items()
}

CANDIDATE_HEADINGS = frozenset(
    title.casefold()
    for role in ("summary", "key_terms", "exercises", "references")
    for title in _EXACT[role].split("|")
    if title
)

_NUMBERING = re.compile(
    r"^(?:\d+(?:\.\d+)*[.)]?|chapter\s+[\divxlc]+[.:]?|unit\s+\w+|part\s+\w+)\s+\S"
)
_INDEX_LINE = re.compile(r"^[A-Za-z][^,]{0,40}, \d+(, \d+)*$")
_DEFINITION = re.compile(r"\b(is|are|refers to|refer to|means|is defined as)\b")


@dataclass(frozen=True)
class RoleLabel:
    """One block's role: the vote result plus the review and abstain flags."""

    role: str
    probability: float
    review: bool
    abstained: bool


def _folded(title: str) -> str:
    """The normalized, casefolded form every lexicon matches on."""
    return normalize_title(title).casefold()


def _has_word(folded: str, word: str) -> bool:
    """A whole-word match of ``word`` in the casefolded title."""
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", folded) is not None


def _keyword_role(folded: str) -> int | None:
    """The one role whose keywords hit, or None for zero or two or more."""
    hits = [role for role in ROLES if any(_has_word(folded, w) for w in _KEYWORD_SETS[role])]
    return ROLE_INDEX[hits[0]] if len(hits) == 1 else None


def _prefix_role(folded: str) -> int | None:
    """The first role, in ROLES order, whose starts list matches the title."""
    for role in ROLES:
        if any(folded.startswith(word) for word in _START_SETS[role]):
            return ROLE_INDEX[role]
    return None


def _exact_role(folded: str) -> int | None:
    """The role whose exact titles hold the whole title."""
    for role in ROLES:
        if folded in _EXACT_SETS[role]:
            return ROLE_INDEX[role]
    return None


def _text_shape_role(text: str) -> int | None:
    """The density vote from the block text, in the spec's fixed order."""
    body = text[:4000]
    if not body.strip():
        return None
    lines = [line for line in body.splitlines() if line.strip()]
    if lines:
        index_lines = sum(bool(_INDEX_LINE.match(line)) for line in lines)
        if index_lines / len(lines) >= 0.4:
            return ROLE_INDEX["index"]
    markers = len(re.findall(r"doi\.org|http|Retrieved|ISBN|pp\. \d|Journal|Press", body))
    if markers / len(body) >= 1 / 500:
        return ROLE_INDEX["references"]
    questions = body.count("?")
    if questions >= 3 and questions / len(body) >= 1 / 250:
        return ROLE_INDEX["exercises"]
    defined = sum(
        1
        for line in lines
        for hit in [_DEFINITION.search(line)]
        if hit is not None and hit.start() < 40
    )
    if defined / len(body) >= 1 / 900:
        return ROLE_INDEX["key_terms"]
    return None


def role_signals(nodes: Sequence[TocNode]) -> np.ndarray:
    """The (n, 7) vote grid: one row per block, one column per signal.

    Columns, in order: title_exact, title_starts, title_keywords,
    title_numbering, book_position, text_shape, parent_exact.
    """
    signals = np.full((len(nodes), N_SIGNALS), MISSING, dtype=int)
    folded = [_folded(node.title) for node in nodes]
    numbered = [bool(_NUMBERING.match(title)) for title in folded]
    anchor = next(
        (node.start_page for node, flag in zip(nodes, numbered, strict=True) if flag), None
    )
    for index, node in enumerate(nodes):
        position: int | None = None
        if folded[index].startswith("appendix"):
            position = ROLE_INDEX["appendix"]
        elif folded[index].startswith("index"):
            position = ROLE_INDEX["index"]
        elif anchor is not None and node.start_page < anchor:
            position = ROLE_INDEX["front_matter"]
        parent_role: int | None = None
        if node.parent is not None:
            parent = folded[node.parent]
            parent_role = _exact_role(parent)
            if parent_role is None:
                parent_role = _prefix_role(parent)
        votes = (
            _exact_role(folded[index]),
            _prefix_role(folded[index]),
            _keyword_role(folded[index]),
            ROLE_INDEX["concept"] if numbered[index] else None,
            position,
            _text_shape_role(node.text),
            parent_role,
        )
        signals[index] = [MISSING if vote is None else vote for vote in votes]
    return signals


def label_roles(nodes: Sequence[TocNode]) -> list[RoleLabel]:
    """Aggregate the votes; an abstained block becomes ``concept`` for review.

    A block whose seven signals are all ``MISSING`` never reaches the
    aggregator. With no voted block at all, every block is abstained.
    """
    if not nodes:
        return []
    signals = role_signals(nodes)
    voted = ~(signals == MISSING).all(axis=1)
    if not voted.any():
        return [RoleLabel("concept", 0.0, True, True) for _ in nodes]
    result: WeakSupervisionResult = aggregate_signals(
        signals[voted], n_classes=len(ROLES), min_signals=ROLE_MIN_SIGNALS
    )
    labels: list[RoleLabel] = []
    seat = 0
    for index in range(len(nodes)):
        if not voted[index]:
            labels.append(RoleLabel("concept", 0.0, True, True))
            continue
        probability = float(result.probabilities[seat].max())
        if result.abstain[seat]:
            labels.append(RoleLabel("concept", probability, True, True))
        else:
            role = ROLES[int(result.labels[seat])]
            labels.append(RoleLabel(role, probability, bool(result.review[seat]), False))
        seat += 1
    return labels
