"""Identity harvest for the role engine (issue #792).

Collects ``(display_name, email)`` pairs from the transcript header, a
sibling ``<stem>.ics`` calendar invite, and the ``<stem>.roles.csv`` sidecar.
Fuzzy linking maps a parsed speaker label to one harvested identity.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

from rapidfuzz import fuzz
from rapidfuzz.distance import JaroWinkler

from corpus_kb.research.role_headers import (
    EMAIL_RE,
    header_identity_pairs,
    speaker_identity_pairs,
)


@dataclass(frozen=True)
class Identity:
    """One harvested person: a display name plus an optional email address."""

    display_name: str
    email: str
    source: str
    is_organizer: bool = False

    @property
    def domain(self) -> str:
        """Lowercase email domain, or empty string when no email was found."""
        return self.email.rsplit("@", 1)[1].lower() if "@" in self.email else ""

    @property
    def local_part(self) -> str:
        """Email local part with separators turned into spaces."""
        local = self.email.split("@", 1)[0].lower()
        return re.sub(r"[._+-]+", " ", local).strip()


@dataclass(frozen=True)
class IdentityRoster:
    """The document's harvested identities, in source-precedence order."""

    identities: tuple[Identity, ...] = field(default_factory=tuple)
    sources: tuple[str, ...] = field(default_factory=tuple)

    @property
    def has_roster(self) -> bool:
        return bool(self.identities)


def normalize_name(raw: str) -> str:
    """Lowercase, punctuation-free label used for exact comparisons."""
    return " ".join(re.sub(r"[^\w@.]+", " ", raw.lower()).split())


def harvest_identities(
    source: str | Path | None = None,
    *,
    header_text: str | None = None,
    speakers: list[str] | None = None,
) -> IdentityRoster:
    """Harvest identities from sidecar, sibling .ics, header, and speaker labels."""
    path = Path(source) if source else None
    found: list[Identity] = []
    seen_emails: set[str] = set()
    seen_names: set[str] = set()
    sources: list[str] = []

    def add(identity: Identity) -> None:
        email_key = identity.email.lower()
        name_key = normalize_name(identity.display_name)
        if not email_key and not name_key:
            return
        if email_key and email_key in seen_emails:
            return
        if not email_key and name_key in seen_names:
            return
        if email_key:
            seen_emails.add(email_key)
        if name_key:
            seen_names.add(name_key)
        found.append(identity)
        if identity.source not in sources:
            sources.append(identity.source)

    if path is not None:
        for identity in _sidecar_identities(path):
            add(identity)
        for identity in _ics_identities(path):
            add(identity)
    if header_text:
        for name, email in header_identity_pairs(header_text):
            add(Identity(display_name=name, email=email, source="header"))
    for speaker in speakers or []:
        for name, email in speaker_identity_pairs(speaker):
            add(Identity(display_name=name, email=email, source="header"))
    return IdentityRoster(tuple(found), tuple(sources))


def link_speaker(
    speaker: str,
    roster: IdentityRoster,
    threshold: float = 82.0,
) -> Identity | None:
    """Link a parsed speaker label to one roster identity.

    Exact email, display-name, and local-part matches win. Otherwise the
    best RapidFuzz token-set / Jaro-Winkler score at or above ``threshold``
    wins (deterministic tiebreak: roster order).
    """
    if not roster.identities or not speaker.strip():
        return None
    label = speaker.strip()
    email_match = EMAIL_RE.search(label)
    if email_match:
        target = email_match.group(0).lower()
        for identity in roster.identities:
            if identity.email.lower() == target:
                return identity
        label = (label[: email_match.start()] + " " + label[email_match.end() :]).strip()
    return _exact_match_identity(label, roster) or _fuzzy_identity(label, roster, threshold)


def _exact_match_identity(label: str, roster: IdentityRoster) -> Identity | None:
    """Exact display-name or local-part match (deterministic roster order)."""
    normalized = normalize_name(label)
    compact = normalized.replace(" ", "")
    if not normalized:
        return None
    for identity in roster.identities:
        name = normalize_name(identity.display_name)
        if name and (normalized == name or compact == name.replace(" ", "")):
            return identity
        local = identity.local_part
        if local and (normalized == local or normalized == local.replace(" ", "")):
            return identity
        if identity.email and label.lower() == identity.email.lower():
            return identity
    return None


def _fuzzy_identity(label: str, roster: IdentityRoster, threshold: float) -> Identity | None:
    """Best score at or above ``threshold``; ties break in roster order."""
    normalized = normalize_name(label)
    if not normalized:
        return None
    best: tuple[float, int, Identity] | None = None
    for index, identity in enumerate(roster.identities):
        score = _best_pair_score(normalized, identity)
        if score >= threshold and (best is None or (score, -index) > (best[0], -best[1])):
            best = (score, index, identity)
    return best[2] if best else None


def _best_pair_score(normalized: str, identity: Identity) -> int:
    """Best of the token-set ratio / Jaro-Winkler scores against the roster."""
    name = normalize_name(identity.display_name)
    local = identity.local_part
    candidates = [value for value in (name, local) if value]
    if not candidates:
        return -1
    return max(
        max(
            fuzz.token_set_ratio(normalized, candidate),
            JaroWinkler.similarity(normalized, candidate) * 100.0,
        )
        for candidate in candidates
    )


def _sidecar_row_identity(row: list[str], email_col: int | None) -> Identity | None:
    # Row-to-identity mapping, peeled from the sidecar scan so that scan
    # stays under the xenon rank ceiling.
    name = row[0].strip()
    email = ""
    if email_col is not None and len(row) > email_col:
        found = EMAIL_RE.search(row[email_col])
        email = found.group(0) if found else ""
    if not email:
        found = EMAIL_RE.search(" ".join(row))
        email = found.group(0) if found else ""
    if name.lower() == "speaker" or not (name or email):
        return None
    return Identity(display_name=name or email, email=email, source="sidecar")


def _sidecar_identities(path: Path) -> list[Identity]:
    sidecar = path.with_name(f"{path.stem}.roles.csv")
    if not sidecar.is_file():
        return []
    out: list[Identity] = []
    with sidecar.open(encoding="utf-8", errors="replace") as handle:
        rows = list(csv.reader(handle))
    if not rows:
        return out
    header = [cell.strip().lower() for cell in rows[0]]
    email_col = header.index("email") if "email" in header else None
    has_header = "role" in header or "speaker" in header
    for row in rows[1:] if has_header else rows:
        if not row:
            continue
        identity = _sidecar_row_identity(row, email_col)
        if identity is not None:
            out.append(identity)
    return out


def _ics_identities(path: Path) -> list[Identity]:
    invite = path.with_name(f"{path.stem}.ics")
    if not invite.is_file():
        return []
    from icalendar import Calendar

    try:
        calendar = Calendar.from_ical(invite.read_bytes())
    except (ValueError, TypeError):
        return []
    out: list[Identity] = []
    for component in calendar.walk():
        if "ORGANIZER" in component:
            identity = _vcal_identity(component.get("ORGANIZER"), organizer=True)
            if identity is not None:
                out.append(identity)
        attendees = component.get("ATTENDEE")
        if attendees is None:
            continue
        items = attendees if isinstance(attendees, list) else [attendees]
        for attendee in items:
            identity = _vcal_identity(attendee, organizer=False)
            if identity is not None:
                out.append(identity)
    return out


def _vcal_identity(value: object, *, organizer: bool) -> Identity | None:
    if value is None:
        return None
    raw = str(value)
    match = EMAIL_RE.search(raw)
    if not match:
        return None
    email = match.group(0)
    cn = ""
    params = getattr(value, "params", None)
    if isinstance(params, dict):
        cn = str(params.get("CN", "")).strip()
    display = cn or email.split("@", 1)[0]
    source = "ics-organizer" if organizer else "ics"
    return Identity(display_name=display, email=email, source=source, is_organizer=organizer)
