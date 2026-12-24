"""Pure role-rule helpers for the role engine (issue #792).

Split from ``roles.py`` to keep every module under the 250-line soft limit.
"""

from __future__ import annotations

from corpus_kb.research.role_config import RoleConfig
from corpus_kb.research.role_identity import EMAIL_RE, Identity, IdentityRoster, normalize_name

GROUP_SIZE_FLOOR = 4
OBSERVER_TALK_SHARE_CEILING = 0.15
Assigned = dict[str, tuple[str, str]]


def _assign_internal_team(
    speakers: dict[str, dict[str, float]], assigned: Assigned, total_words: int
) -> None:
    """Pick the internal moderator and classify remaining internal peers."""
    internal = [speaker for speaker, (role, _) in assigned.items() if role == "internal"]
    if not internal:
        return
    moderator: str | None = None
    if not any(role == "moderator" for role, _ in assigned.values()):
        moderator = max(
            internal,
            key=lambda sp: (
                float(speakers[sp]["question_ratio"]),
                int(speakers[sp]["talk_turns"]),
                -int(speakers[sp]["first_seq"]),
            ),
        )
        ratio = float(speakers[moderator]["question_ratio"])
        assigned[moderator] = ("moderator", f"domain:internal+question_ratio={ratio:.2f}")
    for speaker in internal:
        if speaker == moderator:
            continue
        share = int(speakers[speaker]["words"]) / total_words
        if share < OBSERVER_TALK_SHARE_CEILING:
            assigned[speaker] = ("observer", f"domain:internal+talk_share={share:.2f}")
        else:
            ratio = float(speakers[speaker]["question_ratio"])
            assigned[speaker] = ("participant", f"domain:internal+question_ratio={ratio:.2f}")


def _assign_fallback(
    speakers: dict[str, dict[str, float]], unassigned: list[str], assigned: Assigned
) -> str:
    """Original question-ratio heuristic (no identity matched)."""
    if len(speakers) >= GROUP_SIZE_FLOOR:
        for speaker in unassigned:
            assigned[speaker] = ("unknown", "fallback:heuristic")
        return "group_review"
    moderator = max(
        speakers.items(),
        key=lambda item: (item[1]["question_ratio"], -item[1]["first_seq"]),
    )[0]
    ratio = float(speakers[moderator]["question_ratio"])
    for speaker in unassigned:
        if speaker == moderator:
            assigned[speaker] = ("moderator", f"fallback:heuristic question_ratio={ratio:.2f}")
        else:
            assigned[speaker] = ("participant", "fallback:heuristic")
    return "auto"


def _assign_partial_fallback(
    speakers: dict[str, dict[str, float]], unassigned: list[str], assigned: Assigned
) -> None:
    """Unlinked speakers beside a roster: heuristic, never a second moderator."""
    has_moderator = any(role == "moderator" for role, _ in assigned.values())
    moderator: str | None = None
    if not has_moderator and len(unassigned) < GROUP_SIZE_FLOOR:
        moderator = max(
            unassigned,
            key=lambda sp: (float(speakers[sp]["question_ratio"]), int(speakers[sp]["talk_turns"])),
        )
    for speaker in unassigned:
        ratio = float(speakers[speaker]["question_ratio"])
        if speaker == moderator:
            assigned[speaker] = ("moderator", f"fallback:heuristic question_ratio={ratio:.2f}")
        elif len(unassigned) >= GROUP_SIZE_FLOOR:
            assigned[speaker] = ("unknown", "fallback:heuristic")
        else:
            assigned[speaker] = ("participant", f"fallback:heuristic question_ratio={ratio:.2f}")


def _domain_role(identity: Identity | None, config: RoleConfig) -> str | None:
    if identity is None or not identity.domain:
        return None
    domain = identity.domain
    if domain in config.consumer_domains:
        return "external"
    if config.org_domains:
        return "internal" if domain in config.org_domains else "external"
    return None


def _domain_basis(domain_role: str, identity: Identity) -> str:
    if domain_role == "external":
        return f"domain:external; source={identity.source}; identity={identity.email}"
    return f"domain:internal; source={identity.source}; identity={identity.email}"


def _identity_status(
    speaker: str,
    identity: Identity | None,
    roster: IdentityRoster,
    config: RoleConfig,
) -> str | None:
    if not roster.has_roster and not roster.sources:
        return None
    allowed = _matches_allowlist(speaker, identity, config.known_observers) or _matches_allowlist(
        speaker, identity, config.known_moderators
    )
    if identity is not None or allowed:
        return "linked"
    return "unlinked"


def _matches_allowlist(speaker: str, identity: Identity | None, entries: tuple[str, ...]) -> bool:
    if not entries:
        return False
    keys = {normalize_name(speaker), speaker.lower()}
    if identity is not None:
        keys.update(
            {
                normalize_name(identity.display_name),
                normalize_name(identity.local_part),
                identity.email.lower(),
            }
        )
    for entry in entries:
        raw = entry.strip().lower()
        if raw in keys or normalize_name(raw) in keys:
            return True
        found = EMAIL_RE.search(entry)
        if found and identity is not None and found.group(0).lower() == identity.email.lower():
            return True
    return False
