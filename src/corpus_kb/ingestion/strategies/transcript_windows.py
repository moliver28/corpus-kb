"""Facilitator-less meeting windows (issue #791 protocol v2).

Packs contiguous turns into deterministic 150-300 word windows with a
configurable turn overlap (default 1). Optional prepended context headers
carry the title, date, and speakers for meeting-style chunks.
"""

from __future__ import annotations

from pathlib import Path

from ...domain.transcript import TurnSpec
from .transcript_options import TranscriptOptions


def split_oversized_turns(
    turns: list[TurnSpec],
    turn_metadata: dict[int, dict[str, object]],
    options: TranscriptOptions,
    header_words: int,
    warnings: list[str],
) -> tuple[list[TurnSpec], dict[int, dict[str, object]]]:
    """Keep every single turn under the window word cap before packing."""
    limit = max(1, options.window_max_words - header_words)
    out: list[TurnSpec] = []
    meta_out: dict[int, dict[str, object]] = {}
    for turn in turns:
        rendered = f"{turn.speaker}: {turn.text}"
        if len(rendered.split()) <= limit:
            new_turn = _copy_turn(turn, len(out))
            out.append(new_turn)
            if turn.seq in turn_metadata:
                meta_out[new_turn.seq] = dict(turn_metadata[turn.seq])
            continue
        warnings.append(f"turn seq={turn.seq} exceeds word band; hard-split")
        overhead = len(f"{turn.speaker}:".split())
        budget = max(1, limit - overhead)
        words = turn.text.split()
        first_new_seq = len(out)
        for offset in range(0, len(words), budget):
            piece = TurnSpec(
                seq=len(out),
                speaker=turn.speaker,
                text=" ".join(words[offset : offset + budget]),
                role=turn.role,
                role_in_exchange=turn.role_in_exchange,
                t_start=turn.t_start,
                t_end=turn.t_end,
                media_type=turn.media_type,
                is_codable=turn.is_codable,
                turn_type=turn.turn_type,
            )
            out.append(piece)
        if turn.seq in turn_metadata and first_new_seq < len(out):
            meta_out[first_new_seq] = dict(turn_metadata[turn.seq])
    return out, meta_out


def resolve_context_header(
    parsed_title: str | None,
    parsed_date: str | None,
    parsed_speakers: list[str] | None,
    turns: list[TurnSpec],
    profile_path: str,
    options: TranscriptOptions,
) -> str:
    """Deterministic ``Title | Date | Speakers`` header for meeting chunks."""
    title = options.context_title or parsed_title or _title_from_path(profile_path)
    date = options.context_date or parsed_date
    speakers = list(parsed_speakers or _unique_speakers(turns))
    parts: list[str] = []
    if title:
        parts.append(f"Title: {title}")
    if date:
        parts.append(f"Date: {date}")
    if speakers:
        parts.append(f"Speakers: {', '.join(speakers)}")
    return " | ".join(parts)


def pack_window_ranges(
    turns: list[TurnSpec],
    options: TranscriptOptions,
    header_words: int = 0,
) -> list[tuple[int, int]]:
    """Greedy word-band windows over turns, respecting the overlap setting."""
    if not turns:
        return []
    min_words = max(1, options.window_min_words - header_words)
    max_words = max(min_words, options.window_max_words - header_words)
    counts = [_word_count(turn) for turn in turns]
    total = sum(counts)
    if total <= max_words:
        return [(0, len(turns))]
    overlap = max(0, options.window_overlap)
    windows: list[tuple[int, int]] = []
    start = 0
    count = len(turns)
    while start < count:
        end = start
        words = 0
        while end < count:
            weight = counts[end]
            if end > start and words + weight > max_words:
                break
            words += weight
            end += 1
        windows.append((start, end))
        if end >= count:
            break
        start = max(start + 1, end - overlap)
    return _rebalance_tail(windows, counts, min_words, max_words, overlap)


def _rebalance_tail(
    windows: list[tuple[int, int]],
    counts: list[int],
    min_words: int,
    max_words: int,
    overlap: int,
) -> list[tuple[int, int]]:
    while len(windows) > 1 and _range_words(windows[-1], counts) < min_words:
        _, last_end = windows[-1]
        prev_start, prev_end = windows[-2]
        if _range_words((prev_start, last_end), counts) <= max_words:
            windows.pop()
            windows[-1] = (prev_start, last_end)
            break
        adjusted = False
        for boundary in range(prev_end - 1, prev_start, -1):
            prev_words = _range_words((prev_start, boundary), counts)
            tail_start = max(prev_start + 1, boundary - overlap)
            tail_words = _range_words((tail_start, last_end), counts)
            if min_words <= prev_words <= max_words and min_words <= tail_words <= max_words:
                windows[-2] = (prev_start, boundary)
                windows[-1] = (tail_start, last_end)
                adjusted = True
                break
        if not adjusted:
            break
    return windows


def _range_words(span: tuple[int, int], counts: list[int]) -> int:
    start, end = span
    return sum(counts[start:end])


def _word_count(turn: TurnSpec) -> int:
    return len(f"{turn.speaker}: {turn.text}".split())


def _copy_turn(turn: TurnSpec, seq: int) -> TurnSpec:
    return TurnSpec(
        seq=seq,
        speaker=turn.speaker,
        text=turn.text,
        role=turn.role,
        role_in_exchange=turn.role_in_exchange,
        t_start=turn.t_start,
        t_end=turn.t_end,
        media_type=turn.media_type,
        is_codable=turn.is_codable,
        turn_type=turn.turn_type,
        start_char=turn.start_char,
        end_char=turn.end_char,
    )


def _unique_speakers(turns: list[TurnSpec]) -> list[str]:
    seen: list[str] = []
    for turn in turns:
        if turn.speaker and turn.speaker not in seen:
            seen.append(turn.speaker)
    return seen


def _title_from_path(path: str) -> str | None:
    if not path:
        return None
    stem = Path(path).stem.strip()
    if not stem:
        return None
    return stem.replace("_", " ").replace("-", " ").strip() or None
