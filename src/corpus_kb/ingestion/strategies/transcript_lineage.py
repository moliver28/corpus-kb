"""Zero-seam chunk lineage and ASR metadata attachment (issue #791)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ...domain.transcript import TurnSpec


@dataclass(frozen=True)
class ChunkLineage:
    """Zero-seam lineage stamped on every transcript chunk."""

    parser_id: str
    parser_version: str
    source_hash: str
    format_name: str


def attach_asr_metadata(
    part: list[TurnSpec],
    turn_metadata: Mapping[int, Mapping[str, object]],
    metadata: dict[str, object],
) -> None:
    logprobs: list[float] = []
    words: list[object] = []
    for turn in part:
        extra = turn_metadata.get(turn.seq)
        if not extra:
            continue
        value = extra.get("avg_logprob")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            logprobs.append(float(value))
        raw_words = extra.get("words")
        if isinstance(raw_words, list):
            words.extend(raw_words)
    if logprobs:
        metadata["avg_logprob"] = sum(logprobs) / len(logprobs)
    if words:
        metadata["words"] = words
