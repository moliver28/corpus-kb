"""Transcript protocol v2 (issue #791): subtitle, JSON, docx, turn parsing.

Fixtures per format mirror the parser under tests/fixtures/transcripts.
The tests run offline: no database, no embedder, no Ollama.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from corpus_kb.domain.transcript import TurnSpec
from corpus_kb.research.transcript_parser import (
    PARSER_ID,
    PARSER_VERSION,
    detect_format,
    parse_transcript,
    parse_transcript_text,
)

FIXTURES = Path(__file__).parent / "fixtures" / "transcripts"


@pytest.mark.parametrize(
    ("name", "fmt"),
    [
        ("sample.vtt", "vtt"),
        ("sample.srt", "srt"),
        ("sample.ass", "ass"),
        ("sample.ttml", "ttml"),
        ("sample.sami", "sami"),
        ("sample.docx", "docx"),
        ("whisperx.json", "json"),
        ("sample_interview.txt", "txt"),
    ],
)
def test_detect_format_maps_each_supported_suffix(name: str, fmt: str) -> None:
    assert detect_format(FIXTURES / name) == fmt


def test_whisper_jax_text_is_detected_as_subtitle_content() -> None:
    raw = (FIXTURES / "whisper_jax.txt").read_text(encoding="utf-8")
    parsed = parse_transcript_text(raw, "txt")
    assert parsed.format_name == "whisper_jax"
    assert [turn.speaker for turn in parsed.turns] == ["Moderator", "Participant"]
    assert [turn.text for turn in parsed.turns] == [
        "Welcome to the study.",
        "Yes. The onboarding flow changed last month.",
    ]
    assert parsed.turns[0].t_start == pytest.approx(1.0)
    assert parsed.turns[0].t_end == pytest.approx(4.0)


@pytest.mark.parametrize(
    ("name", "speakers"),
    [
        ("sample.vtt", ["Moderator", "Participant"]),
        ("sample.srt", ["Moderator", "Participant"]),
        ("sample.ass", ["Moderator", "Participant"]),
        ("sample.ttml", ["Moderator", "Participant"]),
        ("sample.sami", ["Moderator", "Participant"]),
    ],
)
def test_subtitle_formats_parse_turns_with_times(name: str, speakers: list[str]) -> None:
    parsed = parse_transcript(FIXTURES / name)
    assert parsed.parse_quality == "verified"
    assert [turn.speaker for turn in parsed.turns] == speakers
    assert parsed.turns[0].t_start == pytest.approx(1.0)
    assert parsed.turns[0].t_end == pytest.approx(4.0)
    assert "Welcome to the study." in parsed.turns[0].text
    assert parsed.turns[1].t_start == pytest.approx(4.0)
    assert parsed.turns[1].t_end is not None and parsed.turns[1].t_end >= 7.0
    assert "onboarding flow changed" in parsed.turns[1].text


def test_vtt_cue_settings_styles_and_voice_tags_are_handled() -> None:
    parsed = parse_transcript(FIXTURES / "sample.vtt")
    first = parsed.turns[0]
    assert first.speaker == "Moderator"
    assert first.text == "Welcome to the study. Can you start?"
    assert "align:start" not in first.text and "<b>" not in first.text


def test_srt_multiline_cue_text_stays_in_one_turn() -> None:
    parsed = parse_transcript(FIXTURES / "sample.srt")
    assert parsed.turns[0].text == "Welcome to the study. Can you start?"


def test_docx_python_docx_path_does_not_call_unstructured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import corpus_kb.partitioning as partitioning

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unstructured partition called with python-docx present")

    monkeypatch.setattr(partitioning, "partition", boom)
    parsed = parse_transcript(FIXTURES / "sample.docx")
    assert parsed.source_type == "docx"
    assert [turn.speaker for turn in parsed.turns] == ["Moderator", "Participant"]


def test_docx_falls_back_to_unstructured_only_when_docx_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import corpus_kb.partitioning as partitioning

    monkeypatch.setitem(sys.modules, "docx", None)
    calls: list[str] = []

    def fake_partition(path: str) -> list[SimpleNamespace]:
        calls.append(path)
        return [SimpleNamespace(text="Moderator: Welcome to the study.")]

    monkeypatch.setattr(partitioning, "partition", fake_partition)
    parsed = parse_transcript(FIXTURES / "sample.docx")
    assert calls
    assert [turn.speaker for turn in parsed.turns] == ["Moderator"]


def test_source_hash_records_raw_file_bytes() -> None:
    path = FIXTURES / "sample.vtt"
    parsed = parse_transcript(path)
    assert parsed.source_hash == hashlib.sha256(path.read_bytes()).hexdigest()
    assert parsed.parser_id == PARSER_ID
    assert parsed.parser_version == PARSER_VERSION


def test_whisperx_json_segments_carry_words_and_speaker() -> None:
    parsed = parse_transcript(FIXTURES / "whisperx.json")
    assert parsed.format_name == "json"
    assert [turn.speaker for turn in parsed.turns] == [
        "SPEAKER_00",
        "SPEAKER_00",
        "SPEAKER_01",
    ]
    assert parsed.turns[0].t_start == pytest.approx(0.0)
    assert parsed.turns[0].t_end == pytest.approx(1.2)
    words = parsed.turn_metadata[0]["words"]
    assert [word["word"] for word in words] == ["Hello", "there."]
    assert words[0]["score"] == pytest.approx(0.99)
    # ASR detail stays parser metadata, never in the TurnSpec contract.
    assert set(TurnSpec.__slots__) == {
        "end_char",
        "identity_status",
        "is_codable",
        "media_type",
        "role",
        "role_basis",
        "role_in_exchange",
        "seq",
        "speaker",
        "start_char",
        "t_end",
        "t_start",
        "text",
        "turn_type",
    }
    assert not hasattr(parsed.turns[0], "avg_logprob")


def test_faster_whisper_json_preserves_avg_logprob_and_words() -> None:
    parsed = parse_transcript(FIXTURES / "faster_whisper.json")
    assert len(parsed.turns) == 2
    assert [turn.t_start for turn in parsed.turns] == pytest.approx([0.0, 2.2])
    assert parsed.turns[0].t_end == pytest.approx(2.0)
    assert parsed.turn_metadata[0]["avg_logprob"] == pytest.approx(-0.25)
    assert parsed.turn_metadata[1]["avg_logprob"] == pytest.approx(-0.4)
    assert parsed.turn_metadata[1]["words"][0]["probability"] == pytest.approx(0.95)


@pytest.mark.parametrize(
    ("name", "speakers", "first_start", "first_end"),
    [
        ("zoom.json", ["Dana", "Eli"], 2.0, 5.5),
        ("teams.json", ["Dana", "Eli"], 2.0, 5.0),
    ],
)
def test_meeting_export_json_shapes_normalize_to_turns(
    name: str, speakers: list[str], first_start: float, first_end: float
) -> None:
    parsed = parse_transcript(FIXTURES / name)
    assert [turn.speaker for turn in parsed.turns] == speakers
    assert parsed.turns[0].t_start == pytest.approx(first_start)
    assert parsed.turns[0].t_end == pytest.approx(first_end)
    assert parsed.turns[0].text == "Let's review the roadmap."


def test_otter_json_resolves_speaker_ids_and_header_metadata() -> None:
    parsed = parse_transcript(FIXTURES / "otter.json")
    assert [turn.speaker for turn in parsed.turns] == ["Moderator", "Participant"]
    assert parsed.title == "Customer Interview"
    assert parsed.date == "2026-12-16"
    assert parsed.turns[1].t_start == pytest.approx(2.1)
    assert parsed.turns[1].t_end == pytest.approx(5.0)
