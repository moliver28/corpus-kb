"""The roles sidecar reaches every transcript ingest path (Arielle, UX1-294)."""

from __future__ import annotations

from pathlib import Path

from corpus_kb.research.linking import link_exchanges
from corpus_kb.research.roles import apply_roles_sidecar, map_roles
from corpus_kb.research.transcript_parser import parse_transcript

CALL = (
    "Alice Park\n0:04\nTell me about onboarding?\n"
    "Bob Lee\n0:09\nIt was fine, mostly.\n"
    "Cara Diaz\n0:20\nI disagreed with the setup?\n"
    "Dan Wu\n0:31\nSame here.\n"
    "Eve Moss\n0:40\nMe too, honestly.\n"
)
ROLES = "speaker,role\nAlice Park,moderator\n" + "".join(
    f"{n},participant\n" for n in ("Bob Lee", "Cara Diaz", "Dan Wu", "Eve Moss")
)


def _parsed(tmp_path: Path, sidecar: bool):
    src = tmp_path / "call.txt"
    src.write_text(CALL, encoding="utf-8")
    if sidecar:
        (tmp_path / "call.roles.csv").write_text(ROLES, encoding="utf-8")
    parsed = parse_transcript(src)
    return src, parsed


def test_five_speakers_stay_unknown_without_a_sidecar(tmp_path: Path) -> None:
    src, parsed = _parsed(tmp_path, sidecar=False)
    assert len({t.speaker for t in parsed.turns}) == 5
    assert map_roles(parsed.turns) == "group_review"
    assert apply_roles_sidecar(parsed.turns, src) is False
    assert {t.role for t in parsed.turns} == {"unknown"}


def test_sidecar_sets_roles_and_exchanges_form(tmp_path: Path) -> None:
    src, parsed = _parsed(tmp_path, sidecar=True)
    map_roles(parsed.turns)
    assert apply_roles_sidecar(parsed.turns, src) is True
    assert parsed.turns[0].role == "moderator" and parsed.turns[0].is_codable is False
    assert all(t.role == "participant" for t in parsed.turns[1:])
    assert len(link_exchanges(parsed.turns)) >= 1
