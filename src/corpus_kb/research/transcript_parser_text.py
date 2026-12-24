"""Labelled-text transcript helpers shared by the parser and subtitles.

"Speaker: text" lines recover turns (bold labels included). Leading
meeting header lines ("Title:", "Date:", "Speakers:") are captured as
document metadata instead of becoming turns.
"""

from __future__ import annotations

import re

from corpus_kb.domain.transcript import TurnSpec

# "Speaker: text", with optional bold markers around the label, the colon,
# or both: "P1: hi", "**P1:** hi", "**P1**: hi". A "**" after the colon
# counts as a closing bold marker only when whitespace or the line end
# follows, so text that itself starts with bold keeps its markers.
SPEAKER_LINE = re.compile(
    r"^\s*(?:\*\*)?([A-Z0-9][\w .'\-]{0,60}?)\s*(?:\*\*)?\s*:\s*(?:\*\*(?=\s|$))?(.+)$"
)

# A bare timestamp line ("4:07", "1:02:03") is never a speaker label; a
# name-only line just before one holds the next speaker's name.
TIMESTAMP_LINE = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?([.,]\d{1,3})?$")
NAME_LINE = re.compile(r"^[A-Z0-9][\w .'\-]{0,60}$")

_HEADER_LINE = re.compile(
    r"^\s*(title|meeting|subject|date|when|speakers?|participants?|attendees?)\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_HEADER_KEYS = {
    "title": "title",
    "meeting": "title",
    "subject": "title",
    "date": "date",
    "when": "date",
    "speaker": "speakers",
    "speakers": "speakers",
    "participant": "speakers",
    "participants": "speakers",
    "attendee": "speakers",
    "attendees": "speakers",
}


def parse_labelled(lines: list[str]) -> list[TurnSpec]:
    """'Speaker: text' recovery; unlabelled prose merges into the last turn."""
    turns: list[TurnSpec] = []
    pending: str | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or TIMESTAMP_LINE.match(stripped):
            continue
        if not turns and pending is None and _HEADER_LINE.match(stripped):
            continue
        match = SPEAKER_LINE.match(stripped)
        if match:
            pending = None
            turns.append(
                TurnSpec(
                    seq=len(turns), speaker=match.group(1).strip(), text=match.group(2).strip()
                )
            )
            continue
        if pending is not None:
            turns.append(TurnSpec(seq=len(turns), speaker=pending, text=stripped))
            pending = None
            continue
        if NAME_LINE.match(stripped) and any(
            TIMESTAMP_LINE.match(s) for s in (t.strip() for t in lines[idx + 1 :]) if s
        ):
            pending = stripped
            continue
        if turns:
            turns[-1].text += " " + stripped
    return turns


def extract_header_metadata(raw: str) -> tuple[str | None, str | None, list[str] | None]:
    """Leading meeting header fields: (title, date, declared speakers)."""
    title: str | None = None
    date: str | None = None
    speakers: list[str] | None = None
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = _HEADER_LINE.match(stripped)
        if match is None:
            # Header block ends at the first content line.
            if title or date or speakers:
                break
            continue
        field = _HEADER_KEYS[match.group(1).lower()]
        value = match.group(2).strip()
        if not value:
            continue
        if field == "title" and title is None:
            title = value
        elif field == "date" and date is None:
            date = value
        elif field == "speakers" and speakers is None:
            speakers = [item.strip() for item in re.split(r"[,;|]", value) if item.strip()]
    return title, date, speakers
