"""Plain-language gate, zero-drift Wave 5A (ASD-STE100, program standard 6).

Vale (``.vale.ini`` + ``styles/CorpusSTE``) lints the Markdown; it cannot
reach Python strings. This module is the Python half of the gate. Run it
with ``pytest -m ste`` (marker registered in ``pyproject.toml``).

Scope (perf-program W0-b, owner ruling 2026-11-27): the gate walks docs
and session-chat/UI strings only. The session-chat/UI walks live in
``tests/test_ui_strings_ste.py`` and
``tests/test_ui_progression_strings_ste.py``; they import the shared
helpers from this module. The error-taxonomy remediation walk and the
MCP tool docstring walk RETIRED from the gate with that ruling; rule 6
plain-English stays binding as authoring guidance for the strings those
walks used to cover.

The remaining check here:

(a) Docs + README: Flesch-Kincaid grade <= 12 per document, and no
    sentence over 30 words inside a quickstart section. Code fences, inline
    code, and HTML are stripped before grading — the gate grades prose.
    The program's binding target is grade <= 9; that ratchet binds the
    Wave 5B REWRITE of the README/docs and is enforced per-file in Wave
    5B's package, not here. Files Wave 5B owns are skipped with a named
    reason until that rewrite lands.

The gate must pass on the tree as committed. Fix flagged strings in your
own scope; list out-of-scope findings in the wave report instead.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import textstat

pytestmark = pytest.mark.ste

REPO = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------
# Shared rules
# ---------------------------------------------------------------------------

# ~15 banned idioms (STE word-choice + house rules). Word-bounded, case
# insensitive. "etc." matches with or without the trailing period.
BANNED_IDIOMS: tuple[str, ...] = (
    "garbage",
    "speak",
    "just",
    "simply",
    "obviously",
    "etc",
    "and so on",
    "please note",
    "in order to",
    "utilize",
    "leverage",
    "prior to",
    "subsequently",
    "in the event that",
    "due to the fact",
)


def _idiom_pattern() -> re.Pattern[str]:
    parts = [re.escape(term).replace(r"\ ", r"\s+") for term in BANNED_IDIOMS]
    etc = r"\betc\b\.?"
    return re.compile(f"(?i)\\b(?:{'|'.join(parts)})\\b|{etc}")


IDIOM_RX = _idiom_pattern()


def _words(sentence: str) -> int:
    return len([w for w in sentence.split() if re.search(r"[A-Za-z0-9]", w)])


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def _strip_markdown(md: str) -> str:
    """Fenced code, inline code, HTML tags, and link URLs out; prose stays."""
    md = re.sub(r"```.*?```", " ", md, flags=re.S)
    md = re.sub(r"`[^`\n]*`", " code ", md)
    md = re.sub(r"<[^>\n]+>", " ", md)
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)
    return md


# ---------------------------------------------------------------------------
# (a) Docs + README
# ---------------------------------------------------------------------------

# Wave 5B owns the README + docs rewrite (program target: grade <= 9 there).
# A file listed here is skipped with its measured grade until that rewrite
# lands. A file NOT listed here that exceeds the grade bound FAILS this gate.
# The list is empty. research/harness-distribution.md left this gate in
# PR #253: it moved to docs/research/, which this docs/*.md scan does not
# cover and which .vale.ini exempts as a frozen research archive.
PENDING_W5B_REWRITE: dict[str, str] = {}

MAX_DOC_GRADE = 12
MAX_QUICKSTART_SENTENCE_WORDS = 30


def _doc_paths() -> list[Path]:
    return [*sorted((REPO / "docs").glob("*.md")), REPO / "README.md"]


@pytest.mark.parametrize("path", _doc_paths(), ids=lambda p: p.name)
def test_doc_readability_grade(path: Path) -> None:
    """Every doc grades at or below the technical ceiling (FK <= 12)."""
    prose = _strip_markdown(path.read_text(encoding="utf-8", errors="replace"))
    grade = float(textstat.flesch_kincaid_grade(prose))
    reason = PENDING_W5B_REWRITE.get(path.name)
    if reason is not None and grade > MAX_DOC_GRADE:
        pytest.skip(f"W5B pending rewrite: FK grade {grade:.1f} > {MAX_DOC_GRADE}. {reason}")
    assert grade <= MAX_DOC_GRADE, (
        f"{path.name}: FK grade {grade:.1f} > {MAX_DOC_GRADE}. Use shorter, everyday sentences."
    )


def test_quickstart_sentences_short() -> None:
    """No sentence over 30 words inside any quickstart/getting-started section."""
    offenders: list[str] = []
    for path in _doc_paths():
        raw = path.read_text(encoding="utf-8", errors="replace")
        parts = re.split(r"^(#{1,6}\s+.+)$", raw, flags=re.M)
        for i in range(1, len(parts) - 1, 2):
            heading = parts[i].lstrip("#").strip()
            if not re.search(r"quick\s*start|getting\s+started", heading, re.IGNORECASE):
                continue
            prose = _strip_markdown(parts[i + 1])
            for sentence in _sentences(prose):
                if _words(sentence) > MAX_QUICKSTART_SENTENCE_WORDS:
                    offenders.append(f"{path.name} [{heading}]: {sentence.strip()[:120]}")
    assert not offenders, (
        f"Quickstart sentences over {MAX_QUICKSTART_SENTENCE_WORDS} words: {offenders}"
    )
