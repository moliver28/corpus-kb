"""Transcript strategy: turn-aligned Q+A chunks with ``qa_context``.

Reuses the research domain's transcript machinery (parse -> roles ->
exchanges) and its chunking taxonomy (qa exchanges vs meeting windows, see
strategies/qa_planning.py) but bypasses Unstructured partitioning entirely:
labelled speaker lines are parsed directly (txt/vtt/srt/ass/ttml/sami/csv/
json in memory; docx via python-docx with parse_transcript).

Every Q+A chunk carries metadata ``qa_context`` {question, participants,
exchange_id}. Facilitator-less content (no moderator/questions detected)
falls back to deterministic 150-300 word turn windows with configurable
turn overlap WITHOUT qa_context — a question that was never there must not
be invented. Token guard: every chunk stays <= 0.8x2048 tokens (chars/4
heuristic); oversized turns are hard-split with a warning.
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import replace
from pathlib import Path

from ...domain.transcript import TurnSpec
from ...research.linking import link_exchanges
from ...research.roles import apply_roles_sidecar, map_roles
from ...research.transcript_parser import (
    PARSER_ID,
    PARSER_VERSION,
    SPEAKER_LINE,
    ParsedTranscript,
    detect_format,
    parse_transcript,
    parse_transcript_text,
)
from ...research.transcript_subtitles import FORMAT_SUFFIXES
from ...research.transcript_turns import merge_same_speaker_turns
from ..base import (
    TRANSCRIPT_STRATEGY_NAME,
    ChunkPlan,
    DetectResult,
    PlannedChunk,
    SourceProfile,
)
from .qa_planning import ChunkLineage, positioned_chunks, reconstruct_turns
from .transcript_options import load_transcript_options
from .transcript_windows import resolve_context_header, split_oversized_turns

_FILENAME_HINTS = ("transcript", "interview")
_HINT_SOURCES = ("transcript", "interview")
_ROLE_WORDS = frozenset(
    {"moderator", "participant", "observer", "interviewer", "interviewee", "facilitator"}
)
_SUBTITLE_SUFFIXES = tuple(FORMAT_SUFFIXES)


class TranscriptStrategy:
    """Turn-aligned Q+A chunking for interview/meeting transcripts."""

    name = TRANSCRIPT_STRATEGY_NAME

    def __init__(
        self,
        *,
        merge_pause_seconds: float | None = None,
        window_overlap: int | None = None,
        window_min_words: int | None = None,
        window_max_words: int | None = None,
        context_headers: bool | None = None,
        context_title: str | None = None,
        context_date: str | None = None,
    ) -> None:
        self._overrides: dict[str, object] = {
            key: value
            for key, value in {
                "merge_pause_seconds": merge_pause_seconds,
                "window_overlap": window_overlap,
                "window_min_words": window_min_words,
                "window_max_words": window_max_words,
                "context_headers": context_headers,
                "context_title": context_title,
                "context_date": context_date,
            }.items()
            if value is not None
        }

    def detect(self, source_type_hint: str | None, filename: str, head: str) -> DetectResult:
        """Recognize transcripts from head bytes + filename — no full parse."""
        reasons: list[tuple[float, str]] = []
        name = (filename or "").lower()
        if any(hint in name for hint in _FILENAME_HINTS):
            reasons.append((0.3, "filename-hint"))
        if name.endswith(_SUBTITLE_SUFFIXES):
            reasons.append((0.4, "subtitle-suffix"))
        if head.lstrip().upper().startswith("WEBVTT"):
            reasons.append((0.5, "webvtt-header"))
        if head.lstrip().startswith("[") and " -> " in head[:200]:
            reasons.append((0.5, "whisper-subtitle"))
        if name.endswith(".csv") and _csv_header_sniff(head):
            reasons.append((0.5, "csv-speaker-header"))
        if name.endswith(".json") and _json_transcript_head(head):
            reasons.append((0.5, "json-transcript"))
        speakers = _head_speakers(head)
        if len(speakers) >= 3 and len(set(speakers)) >= 2:
            if any(speaker.lower() in _ROLE_WORDS for speaker in speakers):
                reasons.append((0.5, "moderator-pattern"))
            else:
                reasons.append((0.3, "speaker-pattern"))
        if source_type_hint in _HINT_SOURCES:
            reasons.append((0.2, "source-type-hint"))
        if not reasons:
            return DetectResult(0.0, "no transcript signal")
        confidence = min(sum(score for score, _ in reasons), 1.0)
        return DetectResult(confidence, max(reasons, key=lambda item: item[0])[1])

    def build_chunks(self, raw: str, filename: str, profile: SourceProfile) -> ChunkPlan:
        """Parse turns, link exchanges, emit qa/turn chunks with lineage."""
        warnings: list[str] = []
        options = load_transcript_options(profile.config)
        if self._overrides:
            options = replace(options, **self._overrides)
        parsed = self._parse(raw, profile)
        turns, turn_metadata = self._merge_turns(
            parsed.turns, parsed.turn_metadata, options.merge_pause_seconds
        )
        header = ""
        if options.context_headers:
            header = resolve_context_header(
                parsed.title,
                parsed.date,
                parsed.speakers,
                turns,
                profile.path,
                options,
            )
        turns, turn_metadata = split_oversized_turns(
            turns,
            turn_metadata,
            options,
            len(header.split()) if header else 0,
            warnings,
        )
        document_text, starts = reconstruct_turns(turns)
        if not turns:
            return ChunkPlan(
                strategy=self.name,
                document_text=document_text,
                empty_reason="no speaker turns recovered from source",
                warnings=warnings,
            )
        if parsed.parse_quality != "verified":
            warnings.append(f"parse_quality={parsed.parse_quality}")
        source_hash = parsed.source_hash or _source_hash(raw, profile)
        lineage = ChunkLineage(
            parser_id=PARSER_ID,
            parser_version=PARSER_VERSION,
            source_hash=source_hash,
            format_name=parsed.format_name,
        )
        # 792's domain-first engine: identity-provenance-aware role mapping
        # over the merged turn list, then the sidecar pass (#733 behavior).
        map_roles(
            turns,
            source=profile.path if profile.is_file else None,
            config=profile.config,
        )
        _apply_roles_sidecar(parsed, profile, turns)
        exchanges = link_exchanges(turns)
        positioned = positioned_chunks(
            turns,
            exchanges,
            starts,
            warnings,
            profile.config,
            lineage=lineage,
            turn_metadata=turn_metadata,
            options=options,
            header=header,
        )
        positioned.sort(key=lambda item: item[0])
        chunks: list[PlannedChunk] = []
        for _, group in positioned:
            for chunk in group:
                chunk.index = len(chunks)
                chunks.append(chunk)
        return ChunkPlan(
            strategy=self.name,
            chunks=chunks,
            document_text=document_text,
            empty_reason=None if chunks else "no exchanges or turns recoverable",
            warnings=warnings,
        )

    def _merge_turns(
        self,
        turns: list[TurnSpec],
        turn_metadata: dict[int, dict[str, object]] | None = None,
        max_pause_s: float = 2.0,
    ) -> tuple[list[TurnSpec], dict[int, dict[str, object]]]:
        return merge_same_speaker_turns(turns, turn_metadata, max_pause_s)

    def _parse(self, raw: str, profile: SourceProfile) -> ParsedTranscript:
        """Files use the full parser (docx included); raw text parses in memory."""
        if profile.is_file:
            path = Path(profile.path)
            if path.exists():
                return parse_transcript(path)
        return parse_transcript_text(raw, detect_format(Path(profile.path)))


def _apply_roles_sidecar(
    parsed: ParsedTranscript, profile: SourceProfile, turns: list[TurnSpec] | None = None
) -> None:
    """Apply the ``speaker,role`` sidecar after map_roles (issue #733)."""
    if profile.is_file:
        apply_roles_sidecar(parsed.turns if turns is None else turns, profile.path)


def _source_hash(raw: str, profile: SourceProfile) -> str:
    if profile.is_file:
        path = Path(profile.path)
        if path.exists():
            return hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _json_transcript_head(head: str) -> bool:
    snippet = head[:4096]
    if not snippet.lstrip().startswith(("{", "[")):
        return False
    return any(
        token in snippet
        for token in ('"segments"', '"transcript"', '"transcripts"', '"utterances"', '"events"')
    )


def _head_speakers(head: str) -> list[str]:
    """Labelled speaker names seen in the head (moderator/participant sniffing)."""
    speakers: list[str] = []
    for line in head.splitlines():
        match = SPEAKER_LINE.match(line.strip())
        if match:
            speakers.append(match.group(1).strip())
        if len(speakers) >= 64:
            break
    return speakers


def _csv_header_sniff(head: str) -> bool:
    lines = head.splitlines()[:1]
    if not lines:
        return False
    cells = [cell.strip().lower() for cell in next(csv.reader(io.StringIO(lines[0])))]
    return "speaker" in cells and "text" in cells
