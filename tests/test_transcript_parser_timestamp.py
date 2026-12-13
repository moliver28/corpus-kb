"""Timestamp lines never parse as speakers; a roles sidecar sets roles (#733).

Persona transcripts put the speaker name on one line, the timestamp on
the next line, then the text. The parser read "4:07" as speaker "4"
saying "07". A sidecar CSV with ``speaker,role`` rows can now set the
roles that ``map_roles`` leaves unknown for groups of four or more
speakers.
"""

from __future__ import annotations

import re
from pathlib import Path

from corpus_kb.domain.transcript import TurnSpec
from corpus_kb.ingestion.base import SourceProfile
from corpus_kb.ingestion.strategies.transcript import (
    TranscriptStrategy,
    _apply_roles_sidecar,
)
from corpus_kb.research.roles import map_roles
from corpus_kb.research.transcript_parser import ParsedTranscript, parse_transcript_text


def _speakers(raw: str) -> list[str]:
    return [turn.speaker for turn in parse_transcript_text(raw).turns]


RESEARCHER_SHAPE = (
    "P1\n4:07\nFirst answer text goes here.\n"
    "P2\n4:12\nSecond answer text goes here.\n"
    "P3\n4:45\nThird answer text goes here.\n"
)


def test_name_plus_timestamp_lines_parse_to_named_speakers() -> None:
    turns = parse_transcript_text(RESEARCHER_SHAPE).turns
    assert [turn.speaker for turn in turns] == ["P1", "P2", "P3"]
    assert all(re.fullmatch(r"\d+", turn.speaker) is None for turn in turns)
    assert [turn.text for turn in turns] == [
        "First answer text goes here.",
        "Second answer text goes here.",
        "Third answer text goes here.",
    ]


def test_bare_timestamp_line_is_not_a_speaker_candidate() -> None:
    assert _speakers("P1: Hello.\n4:07\nP2: Hi.\n") == ["P1", "P2"]


def test_hours_form_bare_timestamp_is_not_a_speaker_candidate() -> None:
    assert _speakers("P1: Hello.\n1:02:03\nP2: Hi.\n") == ["P1", "P2"]


def test_fractional_bare_timestamp_is_not_a_speaker_candidate() -> None:
    assert _speakers("P1: Hello.\n4:07.5\nP2: Hi.\n") == ["P1", "P2"]


def test_name_line_without_timestamp_is_not_a_turn() -> None:
    assert _speakers("P1\nHello there.\nP2: Hi.\n") == ["P2"]


# ---------------------------------------------------------------------------
# Speaker-roles sidecar (issue #733 item 2)
# ---------------------------------------------------------------------------


def _group_turns() -> list[TurnSpec]:
    """Five turns that map_roles sends to group_review (all roles unknown)."""
    names = ("Dana", "Eli", "Fay", "Gus", "Hal")
    turns = [
        TurnSpec(seq=i, speaker=name, text=f"Point {i} from {name} in the group call.")
        for i, name in enumerate(names)
    ]
    status = map_roles(turns)
    assert status == "group_review"
    assert all(turn.role == "unknown" for turn in turns)
    return turns


def test_sidecar_csv_overrides_unknown_group_roles(tmp_path: Path) -> None:
    turns = _group_turns()
    sidecar = tmp_path / "call.roles.csv"
    sidecar.write_text(
        "speaker,role\nDana,customer\nEli,Optro\nFay,Optro\nGus,customer\nHal,Optro\n",
        encoding="utf-8",
    )
    profile = SourceProfile(source_type="transcript", is_file=True, path=str(tmp_path / "call.txt"))
    _apply_roles_sidecar(ParsedTranscript("txt", turns), profile)
    assert [turn.role for turn in turns] == [
        "customer",
        "Optro",
        "Optro",
        "customer",
        "Optro",
    ]


def test_missing_sidecar_keeps_map_roles_outcome(tmp_path: Path) -> None:
    turns = _group_turns()
    profile = SourceProfile(source_type="transcript", is_file=True, path=str(tmp_path / "call.txt"))
    _apply_roles_sidecar(ParsedTranscript("txt", turns), profile)
    assert all(turn.role == "unknown" for turn in turns)


def test_sidecar_ignored_for_raw_text_ingest(tmp_path: Path) -> None:
    turns = _group_turns()
    profile = SourceProfile(source_type="transcript", is_file=False, path="call.txt")
    _apply_roles_sidecar(ParsedTranscript("txt", turns), profile)
    assert all(turn.role == "unknown" for turn in turns)


def test_transcript_strategy_reads_the_sidecar(tmp_path: Path) -> None:
    lines = [
        "Dana\n4:01\nWhat worked in the rollout so far?\n",
        "Eli\n4:05\nThe alerts fired on time.\n",
        "Fay\n4:09\nThe dashboards loaded fast.\n",
        "Gus\n4:14\nThe import queue stalled twice.\n",
        "Hal\n4:20\nThe support inbox stayed quiet.\n",
    ]
    raw = "".join(lines)
    call = tmp_path / "call.txt"
    call.write_text(raw, encoding="utf-8")
    (tmp_path / "call.roles.csv").write_text(
        "speaker,role\nDana,moderator\nEli,participant\nFay,participant\nGus,participant\n"
        "Hal,participant\n",
        encoding="utf-8",
    )
    profile = SourceProfile(source_type="transcript", is_file=True, path=str(call), config={})
    plan = TranscriptStrategy().build_chunks(raw, "call.txt", profile)
    assert plan.chunks
    assert any("qa_context" in chunk.metadata for chunk in plan.chunks)
