"""Subtitle parsing through pysubs2 (issue #791 protocol v2).

pysubs2 (MIT, pure Python) replaces the hand-rolled VTT/SRT regex loop.
It handles spec-compliant WebVTT (cue settings, styling tags), SRT, TTML,
ASS/SSA, SAMI, MicroDVD, and Whisper JAX subtitle lines. This module
keeps the turn-level contract: one TurnSpec per recovered cue with
``t_start`` / ``t_end`` in seconds.
"""

from __future__ import annotations

import re
from itertools import pairwise

import pysubs2

from corpus_kb.domain.transcript import TurnSpec

from .transcript_parser_text import SPEAKER_LINE

VTT_VOICE = re.compile(r"<v(?:\.[^\s>]+)?\s+([^>]+)>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_OVERRIDE = re.compile(r"\{[^}]*\}")
_WHISPER_JAX_LINE = re.compile(r"^\s*\[[^\]]+\s+->\s+[^\]]+\]\s+\S")

FORMAT_SUFFIXES: dict[str, str] = {
    ".vtt": "vtt",
    ".srt": "srt",
    ".ass": "ass",
    ".ssa": "ssa",
    ".ttml": "ttml",
    ".dfxp": "ttml",
    ".smi": "sami",
    ".sami": "sami",
    ".sub": "microdvd",
    ".mpl2": "mpl2",
}


def looks_like_whisper_jax(raw: str) -> bool:
    """True when the text starts with a Whisper JAX ``[start -> end] text`` line."""
    for line in raw.lstrip().splitlines():
        if line.strip():
            return _WHISPER_JAX_LINE.match(line) is not None
    return False


def parse_subtitles(raw: str, fmt: str) -> list[TurnSpec]:
    """Parse subtitle text into timestamped turns with speaker recovery."""
    if fmt == "vtt":
        # Keep unknown tags so the <v Speaker> voice tag survives to be read.
        subs = pysubs2.SSAFile.from_string(raw, format_=fmt, keep_unknown_html_tags=True)
    else:
        subs = pysubs2.SSAFile.from_string(raw, format_=fmt)
    events = list(subs)
    if fmt == "sami":
        _close_sami_events(events)
    return _turns_from_events(events)


def _close_sami_events(events: list[pysubs2.SSAEvent]) -> None:
    """SAMI cues display until the next SYNC; pysubs2 estimates a shorter end."""
    for current, following in pairwise(events):
        if following.start >= current.start:
            current.end = following.start


def _turns_from_events(events: list[pysubs2.SSAEvent]) -> list[TurnSpec]:
    turns: list[TurnSpec] = []
    current_speaker = "unknown"
    for event in events:
        if str(getattr(event, "type", "Dialogue")) != "Dialogue":
            continue
        raw_text = str(getattr(event, "text", "") or "")
        if not raw_text.strip():
            continue
        speaker = str(getattr(event, "name", "") or "").strip()
        voice = VTT_VOICE.search(raw_text)
        if voice is not None:
            speaker = voice.group(1).strip()
        text = _plain_text(event, raw_text)
        if not text:
            continue
        if speaker:
            text = _strip_speaker_prefix(text, speaker)
        else:
            labelled = SPEAKER_LINE.match(text)
            if labelled is not None:
                speaker = labelled.group(1).strip()
                text = labelled.group(2).strip()
        if not speaker:
            speaker = current_speaker
        current_speaker = speaker
        start_ms = int(getattr(event, "start", 0))
        end_ms = int(getattr(event, "end", 0))
        turns.append(
            TurnSpec(
                seq=len(turns),
                speaker=speaker,
                text=text,
                t_start=start_ms / 1000.0,
                t_end=end_ms / 1000.0,
            )
        )
    return turns


def _plain_text(event: pysubs2.SSAEvent, raw_text: str) -> str:
    plaintext = getattr(event, "plaintext", None)
    text = str(plaintext) if isinstance(plaintext, str) else raw_text
    text = _TAG.sub("", text)
    text = _OVERRIDE.sub("", text)
    text = text.replace("\\N", " ").replace("\\n", " ")
    return " ".join(text.split())


def _strip_speaker_prefix(text: str, speaker: str) -> str:
    prefix = re.compile(rf"^\s*{re.escape(speaker)}\s*:\s*", re.IGNORECASE)
    return prefix.sub("", text, count=1).strip()
