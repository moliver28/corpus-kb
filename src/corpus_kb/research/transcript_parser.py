"""Speaker-turn recovery from transcript files (todo-11 (d), v5 §2).

txt first-class ("Speaker: text" lines, bold labels like "**P1:** text"
included); subtitles through pysubs2 (vtt/srt/ass/ssa/ttml/sami/whisper_jax);
csv (speaker,text columns — header-sniffed); JSON ASR/meeting exports
(WhisperX, faster-whisper, Zoom, Teams, Otter); docx via python-docx with
the unstructured partitioner as fallback. Unknown formats fall back to txt
line parsing and are flagged parse_quality=unverified.
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass, field
from pathlib import Path

from corpus_kb.domain.transcript import TurnSpec

from .transcript_json import parse_json_transcript
from .transcript_parser_text import (
    SPEAKER_LINE as SPEAKER_LINE,
)
from .transcript_parser_text import (
    extract_header_metadata,
    parse_labelled,
)
from .transcript_subtitles import (
    FORMAT_SUFFIXES as _SUBTITLE_FORMATS,
)
from .transcript_subtitles import (
    looks_like_whisper_jax,
    parse_subtitles,
)

PARSER_ID = "research.transcript_parser"
PARSER_VERSION = "2"

DOCX_PARSE_QUALITY = "verified"
TXT_PARSE_QUALITY = "verified"
FALLBACK_PARSE_QUALITY = "unverified"


@dataclass
class ParsedTranscript:
    source_type: str
    turns: list[TurnSpec] = field(default_factory=list)
    parse_quality: str = TXT_PARSE_QUALITY
    format_name: str = "txt"
    source_hash: str = ""
    parser_id: str = PARSER_ID
    parser_version: str = PARSER_VERSION
    turn_metadata: dict[int, dict[str, object]] = field(default_factory=dict)
    title: str | None = None
    date: str | None = None
    speakers: list[str] | None = None


def detect_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".txt", ".md"):
        return "txt"
    if suffix == ".csv":
        return "csv"
    if suffix == ".docx":
        return "docx"
    if suffix == ".json":
        return "json"
    if suffix in _SUBTITLE_FORMATS:
        return _SUBTITLE_FORMATS[suffix]
    return "txt"


def infer_source_type(path: Path, turns: list[TurnSpec]) -> str:
    """v5 source-type inference: moderator+participant dialogue => interview."""
    roles = {t.role for t in turns}
    if {"moderator", "participant"} <= roles:
        return "interview"
    if any(t.role == "moderator" for t in turns) and len({t.speaker for t in turns}) > 2:
        return "meeting"
    return "transcript"


def parse_transcript(path: Path) -> ParsedTranscript:
    """Recover speaker turns from a transcript file (any supported format)."""
    fmt = detect_format(path)
    raw_bytes = path.read_bytes()
    source_hash = hashlib.sha256(raw_bytes).hexdigest()
    if fmt == "docx":
        lines = _docx_lines(path)
        turns = parse_labelled(lines)
        return ParsedTranscript("docx", turns, DOCX_PARSE_QUALITY, fmt, source_hash=source_hash)
    raw = raw_bytes.decode("utf-8", errors="replace")
    return parse_transcript_text(raw, fmt, source_hash=source_hash)


def parse_transcript_text(
    raw: str, fmt: str = "txt", source_hash: str | None = None
) -> ParsedTranscript:
    """Recover speaker turns from in-memory content.

    Reuse seam for corpus_kb.ingestion.strategies.transcript: identical
    handling to :func:`parse_transcript` minus docx (which needs a file
    path for the partitioner).
    """
    digest = source_hash or hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if fmt == "json":
        return _parse_json_text(raw, digest)
    subtitle_fmt = _subtitle_format(raw, fmt)
    if subtitle_fmt is not None:
        return _parse_subtitle_text(raw, fmt, subtitle_fmt, digest)
    if fmt == "csv":
        parsed = _parse_csv(raw)
        title, date, speakers = extract_header_metadata(raw)
        if parsed is not None:
            return ParsedTranscript(
                "csv",
                parsed,
                "verified",
                fmt,
                source_hash=digest,
                title=title,
                date=date,
                speakers=speakers,
            )
        return ParsedTranscript(
            "csv",
            parse_labelled(raw.splitlines()),
            FALLBACK_PARSE_QUALITY,
            fmt,
            source_hash=digest,
            title=title,
            date=date,
            speakers=speakers,
        )
    turns = parse_labelled(raw.splitlines())
    title, date, speakers = extract_header_metadata(raw)
    quality = TXT_PARSE_QUALITY if turns else FALLBACK_PARSE_QUALITY
    return ParsedTranscript(
        "txt",
        turns,
        quality,
        fmt,
        source_hash=digest,
        title=title,
        date=date,
        speakers=speakers,
    )


def _subtitle_format(raw: str, fmt: str) -> str | None:
    if fmt in _SUBTITLE_FORMATS.values():
        return fmt
    if fmt == "txt" and looks_like_whisper_jax(raw):
        return "whisper_jax"
    return None


def _parse_subtitle_text(raw: str, fmt: str, subtitle_fmt: str, digest: str) -> ParsedTranscript:
    title, date, speakers = extract_header_metadata(raw)
    try:
        turns = parse_subtitles(raw, subtitle_fmt)
    except Exception:
        return ParsedTranscript(
            fmt,
            [],
            FALLBACK_PARSE_QUALITY,
            subtitle_fmt,
            source_hash=digest,
            title=title,
            date=date,
            speakers=speakers,
        )
    return ParsedTranscript(
        fmt,
        turns,
        "verified",
        subtitle_fmt,
        source_hash=digest,
        title=title,
        date=date,
        speakers=speakers,
    )


def _parse_json_text(raw: str, digest: str) -> ParsedTranscript:
    try:
        parsed = parse_json_transcript(raw)
    except ValueError:
        return ParsedTranscript(
            "json",
            parse_labelled(raw.splitlines()),
            FALLBACK_PARSE_QUALITY,
            "json",
            source_hash=digest,
        )
    quality = TXT_PARSE_QUALITY if parsed.turns else FALLBACK_PARSE_QUALITY
    return ParsedTranscript(
        "json",
        parsed.turns,
        quality,
        "json",
        source_hash=digest,
        turn_metadata=parsed.turn_metadata,
        title=parsed.title,
        date=parsed.date,
        speakers=parsed.speakers,
    )


def _parse_csv(raw: str) -> list[TurnSpec] | None:
    rows = list(csv.reader(io.StringIO(raw)))
    if not rows or len(rows[0]) < 2:
        return None
    header = [cell.strip().lower() for cell in rows[0]]
    if "speaker" in header and "text" in header:
        s_col = header.index("speaker")
        t_col = header.index("text")
        data = rows[1:]
    else:
        s_col, t_col = 0, 1
        data = rows
    turns = [
        TurnSpec(seq=i, speaker=str(row[s_col]).strip(), text=str(row[t_col]).strip())
        for i, row in enumerate(data)
        if len(row) > max(s_col, t_col) and str(row[t_col]).strip()
    ]
    return turns or None


def _docx_lines(path: Path) -> list[str]:
    from corpus_kb.content_limits import enforce_zip_limits

    enforce_zip_limits(path)
    try:
        from docx import Document as DocxDocument
    except ImportError:
        from corpus_kb.partitioning import partition

        return [element.text or "" for element in partition(str(path))]
    document = DocxDocument(str(path))
    lines = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                lines.extend(paragraph.text for paragraph in cell.paragraphs)
    return lines
