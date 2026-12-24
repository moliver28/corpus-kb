"""Turn merging for ASR segments (issue #791 protocol v2).

Consecutive same-speaker segments separated by a short pause collapse into
one contiguous speaker turn before QA planning. TurnSpec stays the only
turn contract; per-turn ASR side metadata (``avg_logprob``, ``words``) rides
along keyed by the new sequence number.
"""

from __future__ import annotations

from collections.abc import Mapping

from corpus_kb.domain.transcript import TurnSpec


def merge_same_speaker_turns(
    turns: list[TurnSpec],
    turn_metadata: Mapping[int, Mapping[str, object]] | None = None,
    max_pause_s: float = 2.0,
) -> tuple[list[TurnSpec], dict[int, dict[str, object]]]:
    """Merge adjacent same-speaker timestamped turns across short pauses."""
    merged: list[TurnSpec] = []
    merged_meta: list[dict[str, object]] = []
    source_meta = turn_metadata or {}
    for turn in turns:
        current_meta = _copy_meta(source_meta.get(turn.seq))
        if merged and _can_merge(merged[-1], turn, max_pause_s):
            previous = merged[-1]
            previous.text = f"{previous.text} {turn.text}".strip()
            previous.t_end = _later_end(previous.t_end, turn.t_end)
            merged_meta[-1] = _combine_meta(merged_meta[-1], current_meta)
            continue
        merged.append(
            TurnSpec(
                seq=len(merged),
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
        )
        merged_meta.append(current_meta)
    metadata = {index: meta for index, meta in enumerate(merged_meta) if meta}
    return merged, metadata


def _can_merge(previous: TurnSpec, current: TurnSpec, max_pause_s: float) -> bool:
    if previous.speaker.strip() != current.speaker.strip():
        return False
    if previous.t_end is None or current.t_start is None:
        return False
    gap = current.t_start - previous.t_end
    return -0.5 <= gap <= max_pause_s


def _later_end(previous_end: float | None, current_end: float | None) -> float | None:
    if previous_end is None:
        return current_end
    if current_end is None:
        return previous_end
    return max(previous_end, current_end)


def _copy_meta(raw: Mapping[str, object] | None) -> dict[str, object]:
    if not raw:
        return {}
    return {str(key): value for key, value in raw.items()}


def _combine_meta(first: dict[str, object], second: dict[str, object]) -> dict[str, object]:
    if not first:
        return second
    if not second:
        return first
    combined = dict(first)
    combined.update(second)
    logprobs = [
        float(value)
        for value in (first.get("avg_logprob"), second.get("avg_logprob"))
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    if logprobs:
        combined["avg_logprob"] = sum(logprobs) / len(logprobs)
    words: list[object] = []
    for source in (first, second):
        raw_words = source.get("words")
        if isinstance(raw_words, list):
            words.extend(raw_words)
    if words:
        combined["words"] = words
    return combined
