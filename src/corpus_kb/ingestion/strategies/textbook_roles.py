"""Seven labeling functions vote a role for each textbook block. Lexicons
match whole headings, not substrings; majority votes decide."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from corpus_kb.coding.aggregation import MISSING, WeakSupervisionResult, aggregate_signals
from corpus_kb.ingestion.strategies.textbook_toc import ROLE_INDEX, ROLES, TocNode, normalize_title

ROLE_MIN_SIGNALS = 3
N_SIGNALS = 7

# "role;exact;starts;keywords" rows, pipes inside each cell; empty = none.
_LEXICON_SPEC = (
    "concept;;;",
    "summary;summary|chapter summary|section summary|key concepts and summary;"
    "summary|key takeaways|recap|chapter review;summary|recap",
    "key_terms;key terms|glossary|vocabulary|terminology;key terms|glossary;"
    "glossary|key terms|vocabulary|terminology",
    "exercises;review questions|critical thinking questions|visual connection questions|review|"
    "practice|exercises|problems|solutions|answers|answer key;"
    "review questions|critical thinking|visual connection|practice|exercises|problems|solutions|"
    "answers|answer key|homework|bringing it together|end of chapter exercises|self check|lab;"
    "question|questions|exercise|exercises|problem|problems|quiz|test|tests|practice|homework|"
    "solution|solutions|answer|answers",
    "references;references|footnotes|bibliography|works cited|further reading|literature cited;"
    "references|footnotes|bibliography|works cited|further reading|literature cited;"
    "reference|references|bibliography|citation|citations|footnote|footnotes",
    "index;index|subject index|name index;index;index",
    "front_matter;blank page|preface|foreword|acknowledgments|acknowledgements|dedication|contents;"
    "about openstax|about our team|about the authors|preface|foreword|acknowledg|dedication;"
    "preface|foreword|acknowledgments",
    "appendix;;appendix;appendix|appendices",
)


def _cells(row: str, column: int) -> frozenset[str]:
    """The lexicon words in one table cell of one spec row."""
    return frozenset(w for w in row.split(";")[column].split("|") if w)


_EXACT_SETS, _START_SETS, _KEYWORD_SETS = (
    {row.split(";")[0]: _cells(row, col) for row in _LEXICON_SPEC} for col in (1, 2, 3)
)

CANDIDATE_HEADINGS = frozenset(
    title.casefold()
    for role in ("summary", "key_terms", "exercises", "references")
    for title in _EXACT_SETS[role]
)

_NUMBERING = re.compile(
    r"^(?:\d+(?:\.\d+)*[.)]?|chapter\s+[\divxlc]+[.:]?|unit\s+\w+|part\s+\w+)\s+\S"
)
_LETTER_SECTION = re.compile(r"^[a-z]\.\d+[.:]?\s+")
_INDEX_LINE = re.compile(r"^[A-Za-z][^,]{0,40}, \d+(, \d+)*$")
_DEFINITION = re.compile(r"\b(is|are|refers to|refer to|means|is defined as)\b")
_MARKERS = r"doi\.org|http|Retrieved|ISBN|pp\. \d|Journal|Press"


@dataclass(frozen=True)
class RoleLabel:
    """One block's role: the vote result plus the review and abstain flags."""

    role: str
    probability: float
    review: bool
    abstained: bool


def strip_numbering(title: str) -> str:
    """Drop a leading section, chapter, appendix, or letter-section number."""
    text = normalize_title(title)
    for pattern in (_NUMBERING, _LETTER_SECTION):
        match = pattern.match(text)
        if match:
            return text[match.end() :]
    return text


def _effective(folded: str) -> str:
    """The heading after the last ``: `` prefix, when one exists."""
    _, sep, rest = folded.rpartition(": ")
    return rest.strip() if sep and rest.strip() else folded


def _application(effective: str) -> bool:
    """True for a trailing-parenthetical or experiment-suffix heading."""
    bare = effective.rstrip(")").strip()
    return effective.endswith(")") or bare.rpartition(" ")[2] == "experiment"


def _exact_role(folded: str) -> int | None:
    """The role whose exact titles hold the whole heading."""
    for role in ROLES:
        if folded in _EXACT_SETS[role]:
            return ROLE_INDEX[role]
    return None


def _prefix_role(*forms: str) -> int | None:
    """The first starts hit on any form, roles in ROLES order."""
    for form in forms:
        for role in ROLES:
            if any(form.startswith(word) for word in _START_SETS[role]):
                return ROLE_INDEX[role]
    return None


def _keyword_role(effective: str) -> tuple[int | None, bool]:
    """The one keyword role; the application form outranks numbering. A
    keyword must equal a whole heading form, never a substring."""
    _, sep, tail = effective.rpartition(", ")
    forms = {effective, tail.strip() if sep else effective, strip_numbering(effective)}
    hits = {role for role in ROLES if _KEYWORD_SETS[role] & forms}
    if len(hits) == 1:
        return ROLE_INDEX[hits.pop()], False
    if not hits and _application(effective):
        return ROLE_INDEX["exercises"], True
    return None, False


def _text_shape_role(text: str, references_ok: bool = True) -> int | None:
    """The density vote from the block text, in the spec's fixed order."""
    body = text[:4000]
    if not body.strip():
        return None
    lines = [line for line in body.splitlines() if line.strip()]
    if lines and sum(bool(_INDEX_LINE.match(line)) for line in lines) / len(lines) >= 0.4:
        return ROLE_INDEX["index"]
    markers = len(re.findall(_MARKERS, body))
    if references_ok and markers / len(body) >= 1 / 500:
        return ROLE_INDEX["references"]
    questions = body.count("?")
    if questions >= 3 and questions / len(body) >= 1 / 250:
        return ROLE_INDEX["exercises"]
    starts = [_DEFINITION.search(line) for line in lines]
    defined = sum(1 for hit in starts if hit is not None and hit.start() < 40)
    if defined / len(body) >= 1 / 900:
        return ROLE_INDEX["key_terms"]
    return None


def _lexicon_votes(head: str, folded: str) -> tuple[int | None, int | None, int | None, bool]:
    """The exact, starts, and keyword votes, with the application flag."""
    exact = _exact_role(folded)
    starts = _prefix_role(head, folded)
    keywords, application = _keyword_role(head)
    if starts is not None and application:
        keywords, application = None, False
    return exact, starts, keywords, application


def _parent_vote(parent: str | None, exact: int | None, starts: int | None) -> int | None:
    """The parent-title vote, dropped when the block's own title spoke."""
    if parent is None or exact is not None or starts is not None:
        return None
    return _exact_role(parent) or _prefix_role(parent)


def _context_votes(
    folded: str, text: str, start_page: int, anchor: int | None
) -> tuple[int | None, int | None]:
    """The book-position and text-shape votes for a wordless-title block."""
    position = None
    if folded.startswith(("appendix", "index")):
        position = _prefix_role(folded)
    elif anchor is not None and start_page < anchor:
        position = ROLE_INDEX["front_matter"]
    before = anchor is None or start_page >= anchor
    return position, _text_shape_role(text, references_ok=before)


def role_signals(nodes: Sequence[TocNode]) -> np.ndarray:
    """The (n, 7) vote grid; a lexicon vote suppresses the block's weaker
    votes. Columns: exact, starts, keywords, numbering, position, shape,
    parent."""
    signals = np.full((len(nodes), N_SIGNALS), MISSING, dtype=int)
    folded = [normalize_title(node.title).casefold() for node in nodes]
    heads = [_effective(title) for title in folded]
    numbered = [bool(_NUMBERING.match(title)) for title in folded]
    anchor = next(
        (node.start_page for node, flag in zip(nodes, numbered, strict=True) if flag), None
    )
    for index, node in enumerate(nodes):
        exact, starts, keywords, application = _lexicon_votes(heads[index], folded[index])
        lexicon = exact is not None or starts is not None or keywords is not None
        numbered_ok = numbered[index] and exact is None and starts is None and not application
        numbering = ROLE_INDEX["concept"] if numbered_ok else None
        position, shape = (None, None)
        if not lexicon:
            position, shape = _context_votes(folded[index], node.text, node.start_page, anchor)
        parent = folded[node.parent] if node.parent is not None else None
        parent_role = _parent_vote(parent, exact, starts)
        votes = [exact, starts, keywords, numbering, position, shape, parent_role]
        signals[index] = [MISSING if vote is None else vote for vote in votes]
    return signals


def label_roles(nodes: Sequence[TocNode]) -> list[RoleLabel]:
    """Aggregate the votes; abstained blocks become ``concept`` for review.
    Wordless-title blocks inherit the nearest role-bearing ancestor."""
    if not nodes:
        return []
    signals = role_signals(nodes)
    voted = ~(signals == MISSING).all(axis=1)
    if not voted.any():
        return [RoleLabel("concept", 0.0, True, True) for _ in nodes]
    result: WeakSupervisionResult = aggregate_signals(
        signals[voted], n_classes=len(ROLES), min_signals=ROLE_MIN_SIGNALS, method="vote"
    )
    labels: list[RoleLabel] = []
    seat = 0
    for index in range(len(nodes)):
        if not voted[index]:
            labels.append(RoleLabel("concept", 0.0, True, True))
            continue
        probability = float(result.probabilities[seat].max())
        if result.abstain[seat] or result.review[seat]:
            labels.append(RoleLabel("concept", probability, True, True))
        else:
            labels.append(RoleLabel(ROLES[int(result.labels[seat])], probability, False, False))
        seat += 1
    return _inherit_roles(nodes, labels)


def _inherit_roles(nodes: Sequence[TocNode], labels: list[RoleLabel]) -> list[RoleLabel]:
    """Give wordless-title blocks the nearest role-bearing ancestor's role."""
    folded = [normalize_title(node.title).casefold() for node in nodes]
    heads = [_effective(title) for title in folded]
    for index, node in enumerate(nodes):
        own = labels[index]
        spoke = (
            _exact_role(folded[index]) is not None
            or _prefix_role(heads[index], folded[index]) is not None
            or _keyword_role(heads[index])[0] is not None
        )
        if own.role != "concept" or spoke:
            continue
        scan: int | None = node.parent
        while scan is not None and labels[scan].role == "concept":
            scan = nodes[scan].parent
        if scan is not None:
            labels[index] = RoleLabel(labels[scan].role, own.probability, True, False)
    return labels
