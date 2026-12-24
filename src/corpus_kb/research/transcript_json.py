"""JSON transcript export adapters (issue #791 protocol v2).

Normalizes WhisperX, faster-whisper, Zoom, Teams, and Otter JSON exports
into turn-level TurnSpec records. ASR confidence (``avg_logprob``) and word
detail stay in side metadata keyed by turn seq — never in the core TurnSpec
schema. Chunk metadata receives this side metadata later.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from corpus_kb.domain.transcript import TurnSpec

_SPEAKER_KEYS = ("speaker", "speaker_name", "speakerName", "speaker_label")
_SPEAKER_KEYS += ("speaker_id", "speakerId", "actor", "participant", "user", "name")
_SPEAKER_KEYS += ("speakerDisplayName", "displayName")
_START_KEYS = ("start", "start_time", "startTime", "start_offset", "startOffset")
_START_KEYS += ("begin", "from", "offset", "ts")
_END_KEYS = ("end", "end_time", "endTime", "end_offset", "endOffset", "to", "end_ts")
_TEXT_KEYS = ("text", "content", "sentence", "transcript", "utterance")
_SEGMENT_KEYS = ("segments", "transcript", "transcripts", "utterances", "timeline")
_SEGMENT_KEYS += ("events", "items", "results", "data", "chunks", "lines")
_SEGMENT_KEYS += ("dialogue", "entries", "dialogues", "messages")
_TIME_RE = re.compile(r"^\s*(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,6}))?\s*$")


@dataclass
class JsonTranscript:
    """Normalized JSON transcript: turns plus document and ASR metadata."""

    turns: list[TurnSpec] = field(default_factory=list)
    turn_metadata: dict[int, dict[str, object]] = field(default_factory=dict)
    title: str | None = None
    date: str | None = None
    speakers: list[str] | None = None


def parse_json_transcript(raw: str) -> JsonTranscript:
    """Parse one JSON transcript export into turns and side metadata."""
    data: Any = json.loads(raw)
    root = data if isinstance(data, dict) else {}
    segments = _find_segments(data)
    speaker_map, declared = _speaker_map(root)
    result = JsonTranscript(
        title=_first_text(root, ("title", "meeting_topic", "subject", "name")),
        date=_first_text(root, ("date", "start_time", "created_at")),
        speakers=declared,
    )
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        text = _segment_text(segment)
        if not text:
            continue
        speaker = _segment_speaker(segment, speaker_map)
        start = _segment_time(segment, _START_KEYS)
        end = _segment_time(segment, _END_KEYS)
        turn = TurnSpec(
            seq=len(result.turns),
            speaker=speaker,
            text=text,
            t_start=start,
            t_end=end,
        )
        result.turns.append(turn)
        meta = _asr_metadata(segment)
        if meta:
            result.turn_metadata[turn.seq] = meta
    return result


def _find_segments(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in _SEGMENT_KEYS:
        value = data.get(key)
        if isinstance(value, list):
            if value and all(isinstance(item, dict) for item in value):
                return value
            if not value:
                continue
        if isinstance(value, dict):
            nested = _find_segments(value)
            if nested:
                return nested
    for value in data.values():
        if isinstance(value, dict):
            nested = _find_segments(value)
            if nested:
                return nested
    return []


def _speaker_map(root: dict[str, Any]) -> tuple[dict[str, str], list[str] | None]:
    raw = root.get("speakers")
    mapping: dict[str, str] = {}
    declared: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                name = _first_text(item, ("speaker_name", "name", "display_name", "label"))
                ident = item.get("speaker_id", item.get("id"))
                if name:
                    declared.append(name)
                    if ident is not None:
                        mapping[str(ident)] = name
            elif isinstance(item, str) and item.strip():
                declared.append(item.strip())
    elif isinstance(raw, dict):
        for ident, name in raw.items():
            if isinstance(name, str) and name.strip():
                mapping[str(ident)] = name.strip()
                declared.append(name.strip())
    else:
        declared = []
    return mapping, declared or None


def _first_text(root: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = root.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _segment_text(segment: dict[str, Any]) -> str:
    for key in _TEXT_KEYS:
        value = segment.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    words = segment.get("words")
    if isinstance(words, list):
        pieces = []
        for word in words:
            if isinstance(word, str):
                pieces.append(word)
            elif isinstance(word, dict) and isinstance(word.get("word"), str):
                pieces.append(word["word"])
        return " ".join(" ".join(pieces).split())
    return ""


def _segment_speaker(segment: dict[str, Any], speaker_map: dict[str, str]) -> str:
    for key in _SPEAKER_KEYS:
        value = segment.get(key)
        if isinstance(value, dict):
            value = value.get("speaker_name") or value.get("name") or value.get("id")
        if value is None:
            continue
        label = str(value).strip()
        if not label:
            continue
        return speaker_map.get(label, label)
    return "unknown"


def _segment_time(segment: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key not in segment:
            continue
        value = _parse_time(segment[key], key)
        if value is not None:
            return value
    for ms_key in (f"{key}_ms" for key in keys):
        if ms_key in segment:
            value = _parse_number(segment[ms_key])
            if value is not None:
                return value / 1000.0
    return None


def _parse_time(value: object, key: str) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if "ms" in key.lower() or "millisecond" in key.lower():
            return number / 1000.0
        return number
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    match = _TIME_RE.match(text)
    if match is not None:
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2))
        seconds = int(match.group(3))
        fraction = match.group(4) or "0"
        millis = int(fraction.ljust(3, "0")[:3]) / 1000.0
        return hours * 3600 + minutes * 60 + seconds + millis
    try:
        return float(text.rstrip("s"))
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.timestamp()


def _parse_number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _asr_metadata(segment: dict[str, Any]) -> dict[str, object]:
    meta: dict[str, object] = {}
    for key in ("avg_logprob", "avgLogProb", "avg_log_prob"):
        if key in segment:
            value = _parse_number(segment[key])
            if value is not None:
                meta["avg_logprob"] = value
                break
    words = segment.get("words")
    if isinstance(words, list) and words:
        meta["words"] = [_json_safe(word) for word in words]
    return meta


def _json_safe(value: Any) -> object:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return str(value)
