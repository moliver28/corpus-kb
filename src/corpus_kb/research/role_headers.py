"""Header and speaker-label identity extraction (issue #792)."""

from __future__ import annotations

import re

from corpus_kb.research.transcript_parser import SPEAKER_LINE

# Header boundary sniffers: the v2 parser owns subtitle parsing through
# pysubs2, so a cue-timestamp line and a VTT voice tag only need shape
# checks here, not a shared parser API (issue #792 on the v2 base).
VTT_CUE_TIME = re.compile(r"^\s*(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*")
VTT_SPEAKER = re.compile(r"<v\s+([^>]+)>")

EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@(?:[\w-]+\.)+[\w-]+")
_NAME_EMAIL = re.compile(
    r"(?<![^<>()\n,;:])(?P<name>[^<>()\n,;:]{1,80}?)\s*[<(]\s*"
    r"(?P<email>[\w.+-]+@(?:[\w-]+\.)+[\w-]+)\s*[>)]"
)
_ATTENDEE_LABEL = re.compile(
    r"^\s*[-*]?\s*(?:attendees?|participants?|present|invitees?|organi[sz]er)\s*[:=-]",
    re.IGNORECASE,
)
_MAX_HEADER_LINES = 120
_MAX_HEADER_LINE_CHARS = 2000


def header_identity_pairs(raw: str) -> list[tuple[str, str]]:
    """Extract (display_name, email) pairs from transcript header lines."""
    lines = raw.splitlines()
    header_lines: list[str] = []
    for line in lines[:_MAX_HEADER_LINES]:
        stripped = line.strip()
        if VTT_CUE_TIME.match(stripped) or VTT_SPEAKER.search(stripped):
            break
        if SPEAKER_LINE.match(stripped) and not _ATTENDEE_LABEL.match(stripped):
            break
        header_lines.append(line)
    out: list[tuple[str, str]] = []
    for line in header_lines:
        line = line[:_MAX_HEADER_LINE_CHARS]
        for match in _NAME_EMAIL.finditer(line):
            name = match.group("name").strip(" \t-*:,")
            if not name or name.lower().endswith(("attendees", "participants", "present")):
                name = match.group("email").split("@", 1)[0]
            out.append((name, match.group("email")))
        if _ATTENDEE_LABEL.match(line) and not _NAME_EMAIL.search(line):
            found = EMAIL_RE.search(line)
            if found:
                email = found.group(0)
                out.append((email.split("@", 1)[0], email))
    return out


def speaker_identity_pairs(speaker: str) -> list[tuple[str, str]]:
    """Extract an identity pair when a speaker label itself holds an email."""
    match = EMAIL_RE.search(speaker)
    if not match:
        return []
    name = (speaker[: match.start()] + " " + speaker[match.end() :]).strip(" <>()")
    return [(name or match.group(0).split("@", 1)[0], match.group(0))]
