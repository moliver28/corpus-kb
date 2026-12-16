"""Find the operation that fits a goal written in plain words.

The ``guide`` op's matcher: the front door to the catalogue. A goal such
as "find duplicate transcripts" ranks the catalogue operations against
:data:`corpus_kb.registry.op_phrases.OP_PHRASES` plus each op's own
name. The rule is the analysis router's
(:mod:`corpus_kb.analysis.question_router_centroids`): a phrase counts
when each of its words appears in the goal, and its weight is its
catalogue-wide specificity (idf). A phrase one op owns is full evidence
(1.0). A phrase many ops share cannot separate them.

Deterministic and pure: no database, no embedder, no config. Same goal,
same catalogue, same ranks.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from types import MappingProxyType
from typing import Final

from corpus_kb.analysis.question_router_centroids import normalize_text
from corpus_kb.contracts.model import Operation
from corpus_kb.registry.op_phrases import OP_PHRASES

__all__ = [
    "DEFAULT_K",
    "GUIDE_OUTCOMES",
    "MAX_K",
    "NEXT_STEP",
    "RESOLVE_MARGIN",
    "RESOLVE_SCORE",
    "OpMatch",
    "find_operations",
    "goal_tokens",
    "guide_status",
]

DEFAULT_K: Final = 3
MAX_K: Final = 10
#: One owned phrase is enough to resolve. The runner-up must sit this far below.
RESOLVE_SCORE: Final = 1.0
RESOLVE_MARGIN: Final = 0.10
GUIDE_OUTCOMES: Final[tuple[str, ...]] = ("resolved", "ambiguous", "insufficient")
#: What the caller does next, one plain sentence per outcome.
NEXT_STEP: Final[Mapping[str, str]] = MappingProxyType(
    {
        "resolved": (
            "Run the top match. Show the other matches when the user wants a different fit."
        ),
        "ambiguous": "Show the user these matches. Ask which one they mean.",
        "insufficient": (
            "No operation matches these words. Describe the goal with other words, or run "
            "`corpus-kb operations` to list every operation."
        ),
    }
)

_MARGIN_EPS: Final = 1e-9
_WORD: Final = re.compile(r"[a-z0-9]+")
_PREFIX_MIN: Final = 4
_VOWELS: Final = "aeiou"
#: Function words only. A verb such as "have" or "show" can separate two goals.
STOPWORDS: Final[frozenset[str]] = frozenset(
    re.findall(
        r"[a-z]+",
        "a an the this that these those is are was were be been being am do does did i we you "
        "he she it they them my our your their its his her me us of to in on at for from with by "
        "and or but not no as into about than then so if can could will would shall should may "
        "might must there here what which who whom whose when where why how all any some each "
        "every both up down out off over under again also just only very",
    )
)

_Phrase = tuple[str, tuple[str, ...]]  # (the phrase as typed, its words)
_Phrases = tuple[_Phrase, ...]


@dataclass(frozen=True)
class OpMatch:
    """One ranked operation: the op, the phrases that matched, and its score."""

    op: Operation
    why: tuple[str, ...]
    score: float


def _stem(word: str) -> str:
    """Fold one plural off a word: ``tags`` to ``tag``, ``studies`` to ``study``."""
    if len(word) <= 3 or not word.endswith("s") or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies"):
        return word[:-3] + ("y" if word[-4] not in _VOWELS else "ie")
    if word.endswith(("sses", "ches", "shes")):
        return word[:-2]
    return word[:-1]


def goal_tokens(text: str) -> tuple[str, ...]:
    """The words that can carry meaning, in order: function words out, plurals folded."""
    return tuple(
        _stem(word)
        for word in _WORD.findall(normalize_text(text))
        if len(word) >= 2 and word not in STOPWORDS
    )


def _same(left: str, right: str) -> bool:
    """Two word forms agree: equal, or one is a four-letter prefix of the other."""
    if left == right:
        return True
    short, long_ = (left, right) if len(left) < len(right) else (right, left)
    return len(short) >= _PREFIX_MIN and long_.startswith(short)


def _contains(phrase: tuple[str, ...], goal: tuple[str, ...]) -> bool:
    """True when each phrase word has a goal word that agrees with it."""
    return all(any(_same(word, other) for other in goal) for word in phrase)


def _key(words: tuple[str, ...]) -> str:
    """The idf key of one phrase: its words, sorted, so word order cannot split it."""
    return " ".join(sorted(words))


@cache
def _table() -> tuple[tuple[Operation, _Phrases], ...]:
    """Every op with its phrases. The op's own name counts as one phrase."""
    from corpus_kb.contracts import OPERATIONS  # lazy: keeps the module import light

    rows: list[tuple[Operation, tuple[_Phrase, ...]]] = []
    for op in OPERATIONS:
        unique: dict[str, _Phrase] = {}
        for phrase in (*OP_PHRASES.get(op.name, ()), op.name.replace("_", " ")):
            words = goal_tokens(phrase)
            if words:
                unique.setdefault(_key(words), (phrase, words))
        rows.append((op, tuple(unique.values())))
    return tuple(rows)


@cache
def _idf() -> Mapping[str, float]:
    """Per phrase ``ln(N/df)/ln(N)``: 1.0 when one op owns it, lower when ops share it."""
    table = _table()
    df: dict[str, int] = {}
    for _op, phrases in table:
        for _typed, words in phrases:
            df[_key(words)] = df.get(_key(words), 0) + 1
    if len(table) <= 1:
        return MappingProxyType(dict.fromkeys(df, 1.0))
    log_n = math.log(len(table))
    weights = {key: math.log(len(table) / count) / log_n for key, count in df.items()}
    return MappingProxyType(weights)


def find_operations(question: str, k: int = DEFAULT_K) -> list[OpMatch]:
    """Rank the catalogue operations that fit one goal, best first.

    Ties break by op name, so the order is stable. ``k`` caps the list
    (1 to :data:`MAX_K`). An op with no matching phrase is not listed.
    """
    if not isinstance(question, str):
        raise TypeError(
            f"question: expected text, got {type(question).__name__}. Pass the goal as a string."
        )
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= MAX_K:
        raise ValueError(f"k: {k!r} is out of range. Use a whole number from 1 to {MAX_K}.")
    goal = goal_tokens(question)
    if not goal:
        return []
    idf = _idf()
    matches: list[OpMatch] = []
    for op, phrases in _table():
        hits = [(phrase, words) for phrase, words in phrases if _contains(words, goal)]
        if hits:
            matches.append(
                OpMatch(
                    op=op,
                    why=tuple(phrase for phrase, _words in hits),
                    score=sum(idf[_key(words)] for _phrase, words in hits),
                )
            )
    matches.sort(key=lambda match: (-match.score, match.op.name))
    return matches[:k]


def guide_status(matches: Sequence[OpMatch]) -> str:
    """``resolved`` when the top match wins by a clear margin, else what the list allows."""
    if not matches:
        return "insufficient"
    if len(matches) == 1:
        return "resolved" if matches[0].score >= RESOLVE_SCORE else "ambiguous"
    top, second = matches[0].score, matches[1].score
    if top >= RESOLVE_SCORE and top - second >= RESOLVE_MARGIN - _MARGIN_EPS:
        return "resolved"
    return "ambiguous"
