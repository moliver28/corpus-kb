"""Transcript strategy v2 behavior (issue #791): turns, lineage, windows.

Offline strategy tests: turn merging, ASR metadata in chunk metadata only,
zero-seam lineage fields and spans, 150-300 word facilitator-less windows
with configurable overlap, and optional prepended context headers.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from corpus_kb.ingestion.base import SourceProfile, validate_plan
from corpus_kb.ingestion.strategies.transcript import TranscriptStrategy
from corpus_kb.research.transcript_parser import parse_transcript_text

FIXTURES = Path(__file__).parent / "fixtures" / "transcripts"


def _profile(
    path: str = "meeting.txt",
    config: dict[str, object] | None = None,
    is_file: bool = False,
) -> SourceProfile:
    return SourceProfile(source_type="transcript", is_file=is_file, path=path, config=config or {})


def _long_meeting_text(turns: int = 60) -> str:
    names = ("Dana", "Eli", "Fay")
    lines = []
    for index in range(turns):
        body = " ".join(f"token{index}word{word}" for word in range(12))
        lines.append(f"{names[index % 3]}: {body}")
    return "\n".join(lines) + "\n"


def test_parse_turns_merges_same_speaker_across_short_pause() -> None:
    parsed = parse_transcript_text((FIXTURES / "whisperx.json").read_text(encoding="utf-8"), "json")
    turns, metadata = TranscriptStrategy()._merge_turns(parsed.turns, parsed.turn_metadata)
    assert [turn.speaker for turn in turns] == ["SPEAKER_00", "SPEAKER_01"]
    assert len(metadata[0]["words"]) == 4
    assert turns[0].text == "Hello there. Hi back."
    assert turns[0].t_start == pytest.approx(0.0)
    assert turns[0].t_end == pytest.approx(2.5)
    assert [turn.seq for turn in turns] == [0, 1]


def test_merge_stops_when_pause_is_long() -> None:
    parsed = parse_transcript_text(
        '{"segments": [{"start": 0, "end": 1, "text": "One.", "speaker": "A"},'
        ' {"start": 9, "end": 10, "text": "Two.", "speaker": "A"}]}',
        "json",
    )
    turns, _ = TranscriptStrategy()._merge_turns(parsed.turns, parsed.turn_metadata)
    assert len(turns) == 2


def test_every_chunk_carries_lineage_and_exact_span() -> None:
    raw = (
        "Moderator: What changed in the rollout?\n"
        "Participant: The import queue stalled twice last week.\n"
    )
    plan = TranscriptStrategy().build_chunks(raw, "call.txt", _profile())
    assert plan.chunks
    source_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    for chunk in plan.chunks:
        assert chunk.metadata["parser_id"] == "research.transcript_parser"
        assert chunk.metadata["parser_version"] == "2"
        assert chunk.metadata["source_hash"] == source_hash
        assert chunk.metadata["source_start_char"] == chunk.source_start_char
        assert chunk.metadata["source_end_char"] == chunk.source_end_char
        assert chunk.source_start_char is not None and chunk.source_end_char is not None
        assert plan.document_text[chunk.source_start_char : chunk.source_end_char] == chunk.text
    assert validate_plan(plan) == []


def test_asr_metadata_lands_in_chunk_metadata_not_turn_contract() -> None:
    raw = (FIXTURES / "faster_whisper.json").read_text(encoding="utf-8")
    plan = TranscriptStrategy().build_chunks(raw, "asr.json", _profile("asr.json"))
    assert plan.chunks
    metadata = plan.chunks[0].metadata
    assert metadata["avg_logprob"] == pytest.approx(-0.325)
    assert [word["word"] for word in metadata["words"]] == ["Welcome", "Tell"]
    # JSON-serializable metadata only (no core-schema ASR columns).
    assert validate_plan(plan) == []


def test_facilitator_less_windows_stay_in_word_band_with_one_turn_overlap() -> None:
    raw = _long_meeting_text()
    plan = TranscriptStrategy().build_chunks(raw, "sync.txt", _profile("sync.txt"))
    assert len(plan.chunks) >= 3
    for chunk in plan.chunks:
        words = len(chunk.text.split())
        assert 150 <= words <= 300, (words, chunk.text[:80])
    for previous, current in zip(plan.chunks, plan.chunks[1:], strict=False):
        shared = set(previous.metadata["turn_seqs"]) & set(current.metadata["turn_seqs"])
        assert len(shared) == 1, (previous.metadata["turn_seqs"], current.metadata["turn_seqs"])


def test_window_overlap_is_configurable() -> None:
    config = {"ingestion": {"transcript": {"window_overlap": 0}}}
    raw = _long_meeting_text()
    plan = TranscriptStrategy().build_chunks(raw, "sync.txt", _profile("sync.txt", config))
    assert len(plan.chunks) >= 2
    for previous, current in zip(plan.chunks, plan.chunks[1:], strict=False):
        shared = set(previous.metadata["turn_seqs"]) & set(current.metadata["turn_seqs"])
        assert shared == set()


def test_optional_context_headers_prepend_title_date_and_speakers() -> None:
    config = {
        "ingestion": {
            "transcript": {
                "context_headers": True,
                "context_title": "Q4 Planning",
                "context_date": "2026-12-16",
            }
        }
    }
    raw = _long_meeting_text()
    plan = TranscriptStrategy().build_chunks(raw, "sync.txt", _profile("sync.txt", config))
    assert plan.chunks
    for chunk in plan.chunks:
        first_line = chunk.text.splitlines()[0]
        assert first_line == ("Title: Q4 Planning | Date: 2026-12-16 | Speakers: Dana, Eli, Fay")
        assert 150 <= len(chunk.text.split()) <= 300
        assert chunk.metadata.get("context_header") == first_line


def test_context_headers_are_off_by_default() -> None:
    raw = _long_meeting_text()
    plan = TranscriptStrategy().build_chunks(raw, "sync.txt", _profile("sync.txt"))
    assert all(not chunk.text.startswith("Title:") for chunk in plan.chunks)
