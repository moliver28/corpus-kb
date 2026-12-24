"""Role and provenance engine (issue #792): domains, invites, fuzzy linking."""

from __future__ import annotations

from pathlib import Path

from corpus_kb.coding.seeded_pack import VALID_ROLES
from corpus_kb.domain.transcript import TurnSpec
from corpus_kb.research.linking import link_exchanges
from corpus_kb.research.roles import (
    apply_roles_sidecar,
    map_roles,
    speaker_role_basis,
)
from corpus_kb.tools.pipeline.research_units import research_document
from corpus_kb.tools.pipeline.transcript_meta import transcript_meta_findings

ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//corpus-kb//test//EN
BEGIN:VEVENT
UID:1
DTSTART:20261216T100000Z
SUMMARY:Interview
ORGANIZER;CN=Alice Park:mailto:alice@acme.com
ATTENDEE;CN=Bob Stone:mailto:bob@acme.com
ATTENDEE;CN=Cara Diaz:mailto:cara@gmail.com
ATTENDEE;CN=Dan Wu:mailto:dan@partner.io
END:VEVENT
END:VCALENDAR
"""


def _turns(*pairs: tuple[str, str]) -> list[TurnSpec]:
    return [TurnSpec(seq=i, speaker=s, text=t) for i, (s, t) in enumerate(pairs)]


def _roster_source(tmp_path: Path, turns: list[TurnSpec]) -> tuple[Path, list[TurnSpec]]:
    src = tmp_path / "call.txt"
    body = "".join(f"{t.speaker}: {t.text}\n" for t in turns)
    src.write_text("Participants:\n" + body, encoding="utf-8")
    (tmp_path / "call.ics").write_text(ICS, encoding="utf-8")
    return src, turns


def test_domain_first_roles_with_invite_roster_and_observer(tmp_path: Path) -> None:
    turns = _turns(
        ("Alice Park", "How did onboarding go?"),
        ("Cara Diaz", "It was rough at first."),
        ("Alice Park", "Why was that?"),
        ("Cara Diaz", "The docs were stale."),
        ("Dan Wu", "Same for my team."),
        ("Bob Stone", "Noted."),
    )
    src, turns = _roster_source(tmp_path, turns)
    config = {"research": {"org_domains": ["acme.com"]}}
    assert map_roles(turns, source=src, config=config) == "auto"
    roles = {t.speaker: t.role for t in turns}
    assert roles == {
        "Alice Park": "moderator",
        "Cara Diaz": "participant",
        "Dan Wu": "participant",
        "Bob Stone": "observer",
    }
    assert all(not t.is_codable for t in turns if t.speaker in ("Alice Park", "Bob Stone"))
    assert all(t.is_codable for t in turns if t.speaker in ("Cara Diaz", "Dan Wu"))
    assert next(t for t in turns if t.speaker == "Alice Park").role_basis.startswith(
        "domain:internal+question_ratio="
    )
    assert next(t for t in turns if t.speaker == "Bob Stone").role_basis.startswith(
        "domain:internal+talk_share="
    )
    assert "domain:external" in next(t for t in turns if t.speaker == "Cara Diaz").role_basis
    exchanges = link_exchanges(turns)
    assert exchanges
    assert all(t.role_in_exchange != "answer" for t in turns if t.speaker == "Bob Stone")


def test_header_identities_and_fuzzy_linking_threshold(tmp_path: Path) -> None:
    src = tmp_path / "call.txt"
    src.write_text(
        "Participants:\nDana Okafor (dana.okafor@acme.com)\nMystery Guest\n"
        "Dana Okafar: How did onboarding feel?\n"
        "Mystery Guest: It was fine.\n",
        encoding="utf-8",
    )
    turns = _turns(
        ("Dana Okafar", "How did onboarding feel?"),
        ("Mystery Guest", "It was fine."),
    )
    config = {"research": {"org_domains": ["acme.com"]}}
    assert map_roles(turns, source=src, config=config) == "auto"
    assert turns[0].role == "moderator"
    assert turns[0].identity_status == "linked"
    assert turns[1].identity_status == "unlinked"
    assert "question_ratio" in speaker_role_basis(turns)
    # Raising the threshold past the fuzzy score drops the link to fallback.
    turns_hi = _turns(
        ("Dana Okafar", "How did onboarding feel?"),
        ("Mystery Guest", "It was fine."),
    )
    high = {"research": {"org_domains": ["acme.com"], "fuzzy_threshold": 99}}
    map_roles(turns_hi, source=src, config=high)
    assert turns_hi[0].role_basis.startswith("fallback:heuristic")
    assert turns_hi[0].identity_status == "unlinked"


def test_allowlists_and_consumer_domains_always_external(tmp_path: Path) -> None:
    src = tmp_path / "call.txt"
    src.write_text(
        "Participants:\nFounder (founder@gmail.com)\nNotetaker (note@acme.com)\n"
        "Founder: Why did we meet?\nNotetaker: Notes.\n",
        encoding="utf-8",
    )
    turns = _turns(
        ("Founder", "Why did we meet?"),
        ("Notetaker", "Notes."),
    )
    config = {
        "research": {
            "org_domains": ["acme.com", "gmail.com"],
            "known_moderators": ["founder"],
            "known_observers": ["note@acme.com"],
        }
    }
    map_roles(turns, source=src, config=config)
    assert turns[0].role == "moderator"
    assert turns[0].role_basis == "allowlist:known_moderators"
    assert turns[1].role == "observer"
    assert turns[1].role_basis == "allowlist:known_observers"
    assert not turns[1].is_codable


def test_sidecar_is_highest_override_and_observer_not_codable(tmp_path: Path) -> None:
    src = tmp_path / "call.txt"
    src.write_text("Alice: hi\nBob: hello\n", encoding="utf-8")
    (tmp_path / "call.roles.csv").write_text(
        "speaker,role\nAlice,moderator\nBob,observer\n", encoding="utf-8"
    )
    turns = _turns(("Alice", "hi"), ("Bob", "hello"))
    map_roles(turns, source=src)
    assert apply_roles_sidecar(turns, src) is True
    assert [t.role for t in turns] == ["moderator", "observer"]
    assert not turns[1].is_codable
    assert turns[1].role_basis == "sidecar:observer"


def test_fallback_without_roster_and_observer_vocabulary() -> None:
    assert "observer" in VALID_ROLES
    turns = _turns(
        ("Interviewer", "How did onboarding go?"),
        ("Dana", "Rough, honestly."),
        ("Interviewer", "Why was that?"),
        ("Dana", "Stale docs."),
    )
    assert map_roles(turns) == "auto"
    assert turns[0].role_basis.startswith("fallback:heuristic")
    assert "question_ratio" in speaker_role_basis(turns)
    five = _turns(*((f"S{i}", f"talking {i}") for i in range(5)))
    assert map_roles(five) == "group_review"
    assert {t.role for t in five} == {"unknown"}


def test_observer_turns_excluded_from_codable_counts_and_findings(tmp_path: Path) -> None:
    src = tmp_path / "call.txt"
    src.write_text(
        "Participants:\nAlice Park (alice@acme.com)\nBob Stone (bob@acme.com)\n"
        "Cara Diaz (cara@gmail.com)\n",
        encoding="utf-8",
    )
    turns = _turns(
        ("Alice Park", "How did onboarding go? " + "word " * 20),
        ("Cara Diaz", "Rough at first. Mail me at cara@example.com."),
        ("Bob Stone", "Noted."),
    )
    map_roles(turns, source=src, config={"research": {"org_domains": ["acme.com"]}})
    doc = research_document(str(src), "transcript", turns)
    codes = {finding.code for finding in transcript_meta_findings(doc)}
    assert "moderator-talk-dominance" in codes
    assert "pii-detected-unredacted" in codes
    # Observer's PII and moderator's words do not become codable PII findings.
    non_codable = [
        chunk for chunk in doc.chunks if chunk.metadata.get("role") in ("moderator", "observer")
    ]
    assert non_codable
    assert not any(chunk.metadata.get("is_codable") for chunk in non_codable)


def test_unresolved_speaker_identity_and_pseudonymized_suppression(tmp_path: Path) -> None:
    src = tmp_path / "call.txt"
    src.write_text(
        "Participants:\nAlice Park (alice@acme.com)\n"
        "Alice Park: Welcome.\n"
        "Mystery Guest: Thanks.\n",
        encoding="utf-8",
    )
    turns = _turns(("Alice Park", "Welcome."), ("Mystery Guest", "Thanks."))
    map_roles(turns, source=src, config={"research": {"org_domains": ["acme.com"]}})
    doc = research_document(str(src), "transcript", turns)
    codes = {finding.code for finding in transcript_meta_findings(doc)}
    assert "unresolved-speaker-identity" in codes
    pii_turns = _turns(("Alice Park", "Reach me at alice@acme.com or 555-123-4567."))
    pii_doc = research_document(str(src), "transcript", pii_turns)
    for chunk in pii_doc.chunks:
        chunk.metadata.update({"role": "participant", "is_codable": True})
    assert "pii-detected-unredacted" in {f.code for f in transcript_meta_findings(pii_doc)}
    for chunk in pii_doc.chunks:
        chunk.metadata["pseudonymized"] = True
    assert "pii-detected-unredacted" not in {f.code for f in transcript_meta_findings(pii_doc)}
