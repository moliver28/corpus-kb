"""The frozen Key-Terms harvest behind the saturation frame.

The frame's ``key_terms`` universe source once ran on the pipeline
gazetteer harvest, so every pipeline harvest change moved the
benchmark universe silently (977 to 800 keys after PR #831). This
module vendors that merged harvest as a frozen snapshot (develop
ebfe0902, frozen 2026-12-28) and the frame no longer imports
pipeline code.

Freeze rule (AM-1106): a change here is a re-baseline. It needs a new
format_version, a sha256 of the new reference, and the regeneration
command recorded in the eval doc. Do not tune it against pipeline
outcomes.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

MAX_TERMS = 2000

#: Lines that name structure, never a concept.
STOP_LINES = frozenset(
    {
        "key terms",
        "summary",
        "chapter",
        "section",
        "figure",
        "table",
        "unit",
        "part",
        "example",
        "note",
        "review",
    }
)

#: The inline definition shape: a capitalized subject before ``is``/``means``.
_INLINE = re.compile(r"^([A-Z][\w' -]{1,40}?) (is|are|refers to|refer to|means|is defined as)\b")

#: Punctuation that marks a line as prose, not a term.
_END_PUNCT = (".", ",", ";", ":", "!", "?")

_SHORT_MIN = 2
_SHORT_MAX = 60
_MAX_WORDS = 6

#: Role headings the harvest must never emit. Frozen value of
#: ``textbook_roles.CANDIDATE_HEADINGS`` at snapshot ebfe0902.
_CANDIDATE_HEADINGS = frozenset(
    {
        "answer key",
        "answers",
        "bibliography",
        "chapter summary",
        "critical thinking questions",
        "exercises",
        "footnotes",
        "further reading",
        "glossary",
        "key concepts and summary",
        "key terms",
        "literature cited",
        "practice",
        "problems",
        "references",
        "review",
        "review questions",
        "section summary",
        "solutions",
        "summary",
        "terminology",
        "visual connection questions",
        "vocabulary",
        "works cited",
    }
)


def _term_line(line: str) -> str | None:
    """The casefolded term a short glossary line holds, or None."""
    stripped = line.strip()
    if not _SHORT_MIN <= len(stripped) <= _SHORT_MAX:
        return None
    if len(stripped.split()) > _MAX_WORDS or stripped.endswith(_END_PUNCT):
        return None
    key = stripped.casefold()
    # A two-column glossary extracts as all term lines first, then all
    # definition lines, so a short definition passes the shape rule when
    # a longer line follows it. Definitions open with an article, review
    # options carry a "x. " prefix, and numbered lines are prose. Real
    # glossary terms never start that way (verified against the index
    # headwords of the golden book), so the shapes reject cleanly.
    if key.startswith(("a ", "an ", "the ")) or key[0].isdigit() or re.match(r"[a-z]\.", key):
        return None
    if key in STOP_LINES or key in _CANDIDATE_HEADINGS:
        return None
    return key


def harvest_terms(texts: Sequence[str]) -> list[str]:
    """The terms in Key Terms block texts: unique, sorted, capped.

    A term comes from a short line (2 to 60 characters, at most 6
    words, no end punctuation) that a longer line follows, or from an
    inline definition. Lines that name a role heading or a stop word
    never become terms. The rules are frozen: pipeline harvest changes
    cannot move the frame.
    """
    terms: set[str] = set()
    for text in texts:
        lines = text.splitlines()
        for index, line in enumerate(lines):
            term = _term_line(line)
            if term is not None and index + 1 < len(lines):
                nxt = lines[index + 1].strip()
                if len(nxt) > len(line.strip()):
                    terms.add(term)
            inline = _INLINE.match(line.strip())
            if inline is not None:
                key = inline.group(1).strip().casefold()
                if key and key not in STOP_LINES and key not in _CANDIDATE_HEADINGS:
                    terms.add(key)
    return sorted(terms)[:MAX_TERMS]


def harvest_definitions(texts: Sequence[str]) -> dict[str, str]:
    """Term-to-definition pairs the Key Terms lines carry; first one wins.

    The line rules match :func:`harvest_terms`. A short glossary line
    keeps the longer line under it as the definition. An inline line
    keeps the words after the verb (``Homeostasis is balance`` keeps
    ``balance``); that tail must start with a letter. Lines that name a
    role heading or a stop word never yield a pair, so every key is a
    term :func:`harvest_terms` accepts.
    """
    pairs: dict[str, str] = {}
    for text in texts:
        lines = text.splitlines()
        for index, line in enumerate(lines):
            stripped = line.strip()
            term = _term_line(line)
            if term is not None and index + 1 < len(lines):
                nxt = lines[index + 1].strip()
                if len(nxt) > len(stripped):
                    pairs.setdefault(term, nxt)
            inline = _INLINE.match(stripped)
            if inline is not None:
                key = inline.group(1).strip().casefold()
                definition = stripped[inline.end() :].strip()
                if (
                    key
                    and key not in STOP_LINES
                    and key not in _CANDIDATE_HEADINGS
                    and definition[:1].isalpha()
                ):
                    pairs.setdefault(key, definition)
    return pairs


def term_matcher(terms: Sequence[str]) -> re.Pattern[str]:
    """One word-bounded, case-insensitive pattern, longest term first.

    Frozen snapshot of the pipeline matcher at develop ebfe0902 (AM-24b
    matcher law): the incidence test and the pipeline agree by
    construction, and pipeline matcher changes cannot drift the measure.
    """
    ordered = sorted({term.casefold() for term in terms}, key=lambda term: (-len(term), term))
    if not ordered:
        return re.compile(r"(?!)")
    body = "|".join(re.escape(term) for term in ordered)
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)


def find_terms(pattern: re.Pattern[str], text: str) -> list[str]:
    """Each canonical term the text mentions, in first-match order.

    Frozen snapshot of the pipeline matcher at develop ebfe0902.
    """
    found: list[str] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        term = match.group(0).casefold()
        if term not in seen:
            seen.add(term)
            found.append(term)
    return found
