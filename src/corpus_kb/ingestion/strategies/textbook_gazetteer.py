"""The key-term gazetteer: a book's own glossary becomes the term list.

``harvest_terms`` reads Key Terms block text and pulls candidate terms
two ways: a short line followed by a longer line (the glossary shape),
and an inline definition (``Homeostasis is ...``). Role headings, stop
lines, definition sentences (article-initial), review-option lines, and
numbered lines never become terms. ``harvest_definitions`` returns the
same lines as term-to-definition pairs. ``term_matcher`` builds one
longest-first, word-bounded, case-insensitive pattern; ``find_terms``
lists the canonical terms a text mentions, in first-match order.
``cover_blocks`` runs a greedy minimum cover of blocks over the terms.

Pure stdlib and deterministic: terms are unique by casefold, sorted,
and capped, so the same book always yields the same term list.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from corpus_kb.ingestion.strategies.textbook_roles import CANDIDATE_HEADINGS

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

#: Footer markers: a line that carries one is page furniture, never a
#: term source. The cnx.org license footer ("This content is available
#: for free at http://...") matched the inline shape and leaked a term.
_BOILERPLATE_MARKERS = ("http", "this content")

#: Punctuation that marks a line as prose, not a term.
_END_PUNCT = (".", ",", ";", ":", "!", "?")

_SHORT_MIN = 2
_SHORT_MAX = 60
_MAX_WORDS = 6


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
    if key in STOP_LINES or key in CANDIDATE_HEADINGS:
        return None
    return key


def harvest_terms(texts: Sequence[str]) -> list[str]:
    """The terms in Key Terms block texts: unique, sorted, capped.

    A term comes from a short line (2 to 60 characters, at most 6
    words, no end punctuation) that a longer line follows, from an
    inline definition, or from a run of three or more consecutive
    passing lines (the back-glossary list shape, where curated term
    lines sit together with no definition under each one). Lines that
    name a role heading or a stop word never become terms.
    """
    terms: set[str] = set()
    for text in texts:
        lines = text.splitlines()
        for index, line in enumerate(lines):
            if any(marker in line.casefold() for marker in _BOILERPLATE_MARKERS):
                continue
            term = _term_line(line)
            if term is not None and index + 1 < len(lines):
                nxt = lines[index + 1].strip()
                if len(nxt) > len(line.strip()):
                    terms.add(term)
            inline = _INLINE.match(line.strip())
            if inline is not None:
                key = inline.group(1).strip().casefold()
                # The subject of an inline definition that opens with an
                # article is a sentence piece, never a term; the same
                # rule the term-line and bold paths already apply.
                if key.startswith(("a ", "an ", "the ")):
                    continue
                if key and key not in STOP_LINES and key not in CANDIDATE_HEADINGS:
                    terms.add(key)
        run: list[str] = []
        for line in lines:
            term = _term_line(line)
            if term is None:
                if len(run) >= 3:
                    terms.update(run)
                run.clear()
            else:
                run.append(term)
        if len(run) >= 3:
            terms.update(run)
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
            if any(marker in stripped.casefold() for marker in _BOILERPLATE_MARKERS):
                continue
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
                    and key not in CANDIDATE_HEADINGS
                    and not key.startswith(("a ", "an ", "the "))
                    and definition[:1].isalpha()
                ):
                    pairs.setdefault(key, definition)
    return pairs


def term_matcher(terms: Sequence[str]) -> re.Pattern[str]:
    """One word-bounded, case-insensitive pattern, longest term first.

    Longest-first alternation makes ``active transport`` win over its
    ``transport`` tail. An empty term list gives a pattern that never
    matches.
    """
    ordered = sorted({term.casefold() for term in terms}, key=lambda term: (-len(term), term))
    if not ordered:
        return re.compile(r"(?!)")
    body = "|".join(re.escape(term) for term in ordered)
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)


def find_terms(pattern: re.Pattern[str], text: str) -> list[str]:
    """Each canonical term the text mentions, in first-match order."""
    found: list[str] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        term = match.group(0).casefold()
        if term not in seen:
            seen.add(term)
            found.append(term)
    return found


def _counterpart(word: str) -> str | None:
    """The deterministic singular or plural form of a word, or None."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "xes", "zes", "ses")) and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) > 3:
        return word[:-1]
    if not word.endswith("s"):
        return word + ("es" if word.endswith(("x", "z", "ch", "sh")) else "s")
    return None


def dual_form_terms(terms: Sequence[str], text: str) -> list[str]:
    """Morphological counterparts of terms that the text itself carries.

    For each term, build the deterministic singular or plural form of
    its last word. The counterpart joins the result only when the text
    holds it as a whole word, so an emitted name is always literally
    present in the book's own text (zero-hallucination constraint).
    The result is sorted and never repeats an input term.
    """
    known = {term.strip().casefold() for term in terms}
    found: list[str] = []
    for term in sorted(known):
        word = term.strip().casefold()
        parts = word.rsplit(" ", 1)
        counterpart = _counterpart(parts[-1])
        if counterpart is None:
            continue
        candidate = " ".join([*parts[:-1], counterpart])
        if candidate in known:
            continue
        pattern = re.compile(rf"(?<!\w){re.escape(candidate)}(?!\w)", re.IGNORECASE)
        if pattern.search(text):
            found.append(candidate)
    return sorted(found)


def cover_blocks(block_texts: Sequence[str], terms: Sequence[str]) -> frozenset[int]:
    """Greedy minimum cover: block indexes that together mention all terms.

    Each step takes the block covering the most still-uncovered terms;
    equal counts go to the lower block index, so the result is
    deterministic. A block that adds no new term never joins, and the
    walk stops when nothing is left or nothing new is reachable.
    """
    pattern = term_matcher(terms)
    coverage = [set(find_terms(pattern, text)) for text in block_texts]
    remaining = {term for found in coverage for term in found}
    chosen: set[int] = set()
    while remaining:
        best = min(
            range(len(coverage)),
            key=lambda index: (-len(coverage[index] & remaining), index),
        )
        gain = coverage[best] & remaining
        if not gain:
            break
        chosen.add(best)
        remaining -= gain
    return frozenset(chosen)
