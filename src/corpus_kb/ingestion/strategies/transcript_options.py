"""Optional transcript strategy settings (issue #791 protocol v2).

Reads the optional ``ingestion.transcript`` block from the resolved config
mapping. The keys have code defaults and are absent from the shipped
config.yaml defaults, so a user opts in without changing global config.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class TranscriptOptions:
    """Turn-merging and facilitator-less window settings for transcripts."""

    merge_pause_seconds: float = 2.0
    window_overlap: int = 1
    window_min_words: int = 150
    window_max_words: int = 300
    context_headers: bool = False
    context_title: str | None = None
    context_date: str | None = None


def load_transcript_options(config: Mapping[str, object] | None) -> TranscriptOptions:
    """Resolve the optional ``ingestion.transcript`` keys with safe defaults."""
    raw = _transcript_block(config)
    defaults = TranscriptOptions()
    headers_value = raw.get(
        "context_headers",
        raw.get("prepend_context_headers", raw.get("context_header", False)),
    )
    headers_block = headers_value if isinstance(headers_value, Mapping) else {}
    context_headers = bool(headers_value) if headers_value else False
    title = _text(
        raw.get("context_title", raw.get("title", headers_block.get("title"))),
    )
    date = _text(
        raw.get("context_date", raw.get("date", headers_block.get("date"))),
    )
    min_words = _int(
        raw.get("window_min_words", raw.get("min_words")),
        defaults.window_min_words,
        floor=1,
    )
    max_words = _int(
        raw.get("window_max_words", raw.get("max_words")),
        defaults.window_max_words,
        floor=min_words,
    )
    return TranscriptOptions(
        merge_pause_seconds=_float(
            _first_present(
                raw,
                (
                    "merge_pause_seconds",
                    "merge_gap_seconds",
                    "turn_merge_max_pause_s",
                    "turn_merge_pause_s",
                    "turn_merge_pause_seconds",
                    "merge_pause_s",
                    "merge_max_pause_s",
                ),
            ),
            defaults.merge_pause_seconds,
        ),
        window_overlap=_int(
            raw.get(
                "window_overlap",
                raw.get("window_overlap_turns", raw.get("overlap_turns")),
            ),
            defaults.window_overlap,
            floor=0,
        ),
        window_min_words=min_words,
        window_max_words=max_words,
        context_headers=context_headers,
        context_title=title,
        context_date=date,
    )


def _first_present(raw: Mapping[str, object], keys: tuple[str, ...]) -> object:
    for key in keys:
        if key in raw:
            return raw[key]
    return None


def _transcript_block(config: Mapping[str, object] | None) -> Mapping[str, object]:
    if not config:
        return {}
    ingestion = config.get("ingestion")
    if not isinstance(ingestion, Mapping):
        return {}
    raw = ingestion.get("transcript", ingestion.get("transcript_options"))
    return raw if isinstance(raw, Mapping) else {}


def _float(value: object, default: float) -> float:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    if isinstance(value, str):
        try:
            return max(0.0, float(value))
        except ValueError:
            return default
    return default


def _int(value: object, default: int, floor: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int):
        return max(floor, value)
    if isinstance(value, float):
        return max(floor, int(value))
    if isinstance(value, str):
        try:
            return max(floor, int(value))
        except ValueError:
            return default
    return default


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None
