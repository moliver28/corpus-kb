"""Speaker role and provenance engine (issue #792; extends todo-11 (d)).

Domain-first role rule: matched org-domain speakers are the internal team
(highest (question_ratio, talk_turns) becomes moderator, low-talk peers
become observers); matched external-domain speakers are participants.
Unmatched speakers fall back to the original question-ratio heuristic.
Every turn carries its rule path in ``role_basis`` (zero-seam lineage).
"""

from __future__ import annotations

import csv
from collections.abc import Mapping
from pathlib import Path

from corpus_kb.domain.transcript import TurnSpec
from corpus_kb.research.role_config import RoleConfig
from corpus_kb.research.role_identity import (
    Identity,
    IdentityRoster,
    harvest_identities,
    link_speaker,
)
from corpus_kb.research.role_rules import (
    GROUP_SIZE_FLOOR,
    Assigned,
    _assign_fallback,
    _assign_internal_team,
    _assign_partial_fallback,
    _domain_basis,
    _domain_role,
    _identity_status,
    _matches_allowlist,
)

NON_CODABLE_ROLES = frozenset({"moderator", "observer"})
_TEXT_SUFFIXES = {".txt", ".md", ".vtt", ".srt", ".csv"}


def map_roles(
    turns: list[TurnSpec],
    *,
    source: str | Path | None = None,
    config: Mapping[str, object] | None = None,
    roster: IdentityRoster | None = None,
) -> str:
    """Assign roles in place; returns 'auto' | 'group_review' | 'no_roles'."""
    speakers = _speaker_stats(turns)
    if not speakers:
        return "no_roles"
    role_config = RoleConfig.from_config(config)
    if roster is None:
        roster = _roster_for(source, turns)
    linked: dict[str, Identity | None] = {
        speaker: link_speaker(speaker, roster, role_config.fuzzy_threshold) for speaker in speakers
    }
    total_words = sum(int(stats["words"]) for stats in speakers.values()) or 1
    assigned: Assigned = {}
    for speaker in speakers:
        identity = linked[speaker]
        if _matches_allowlist(speaker, identity, role_config.known_observers):
            assigned[speaker] = ("observer", "allowlist:known_observers")
        elif _matches_allowlist(speaker, identity, role_config.known_moderators):
            assigned[speaker] = ("moderator", "allowlist:known_moderators")
        else:
            domain_role = _domain_role(identity, role_config)
            if domain_role == "external" and identity is not None:
                assigned[speaker] = ("participant", _domain_basis("external", identity))
            elif domain_role == "internal" and identity is not None:
                assigned[speaker] = ("internal", _domain_basis("internal", identity))
    _assign_internal_team(speakers, assigned, total_words)
    unassigned = [speaker for speaker in speakers if speaker not in assigned]
    if not assigned:
        status = _assign_fallback(speakers, unassigned, assigned)
    else:
        if unassigned:
            _assign_partial_fallback(speakers, unassigned, assigned)
        status = "auto"
    for turn in turns:
        role, basis = assigned[turn.speaker]
        turn.role = role
        turn.role_basis = basis
        turn.identity_status = _identity_status(
            turn.speaker, linked[turn.speaker], roster, role_config
        )
        if status == "group_review":
            turn.is_codable = turn.role_in_exchange != "instruction"
        else:
            turn.is_codable = turn.role not in NON_CODABLE_ROLES
    return status


def apply_roles_sidecar(turns: list[TurnSpec], source: str | Path) -> bool:
    """Apply ``<stem>.roles.csv`` (``speaker,role``) next to the source file.

    The highest-precedence human override: runs after ``map_roles`` and wins
    over every rule. Moderator and observer turns are not codable. Returns
    True when a sidecar exists and matched at least one turn speaker.
    """
    path = Path(source)
    sidecar = path.with_name(f"{path.stem}.roles.csv")
    if not sidecar.is_file():
        return False
    roles: dict[str, str] = {}
    with sidecar.open(encoding="utf-8", errors="replace") as handle:
        for row in csv.reader(handle):
            if len(row) >= 2 and row[0].strip() and row[1].strip().lower() != "role":
                roles[row[0].strip()] = row[1].strip()
    changed = False
    for turn in turns:
        if turn.speaker in roles:
            turn.role = roles[turn.speaker]
            turn.is_codable = turn.role not in NON_CODABLE_ROLES
            turn.role_basis = f"sidecar:{turn.role}"
            changed = True
    return changed


def speaker_role_basis(turns: list[TurnSpec]) -> str:
    """Document-level role basis: rule paths and inputs used, deterministic."""
    biases = sorted({turn.role_basis for turn in turns if turn.role_basis})
    if biases:
        return "; ".join(biases)
    speakers = _speaker_stats(turns)
    if not speakers:
        return "no speakers recovered"
    if len(speakers) >= GROUP_SIZE_FLOOR:
        return f"group of {len(speakers)} speakers; human confirm required"
    moderator = max(
        speakers.items(),
        key=lambda item: (item[1]["question_ratio"], -item[1]["first_seq"]),
    )[0]
    stats = speakers[moderator]
    return (
        f"auto: {moderator} question_ratio={stats['question_ratio']:.2f}, "
        f"first utterance seq={stats['first_seq']}"
    )


def _roster_for(source: str | Path | None, turns: list[TurnSpec]) -> IdentityRoster:
    header_text = _read_header(source)
    speakers = sorted({turn.speaker for turn in turns})
    return harvest_identities(source, header_text=header_text, speakers=speakers)


def _read_header(source: str | Path | None) -> str | None:
    if source is None:
        return None
    path = Path(source)
    if path.suffix.lower() not in _TEXT_SUFFIXES or not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _speaker_stats(turns: list[TurnSpec]) -> dict[str, dict[str, float]]:
    stats: dict[str, dict[str, float]] = {}
    for turn in turns:
        entry = stats.setdefault(
            turn.speaker,
            {"n": 0, "questions": 0, "first_seq": turn.seq, "talk_turns": 0, "words": 0},
        )
        entry["n"] += 1
        entry["talk_turns"] += 1
        entry["questions"] += 1 if "?" in turn.text else 0
        entry["words"] += len(turn.text.split())
    for entry in stats.values():
        entry["question_ratio"] = entry["questions"] / entry["n"] if entry["n"] else 0.0
    return stats
