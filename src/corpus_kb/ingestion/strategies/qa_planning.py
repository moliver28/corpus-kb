"""Deterministic turn-aligned chunk planning for the transcript strategy.

Pure functions: no strategy state, no model calls. Groups speaker turns into
Q+A exchange chunks (each carrying ``qa_context``) and meeting-window chunks
for facilitator-less leftovers (no invented questions), all split at the
0.8x2048-token budget on turn boundaries. Every chunk carries the parser
lineage (parser id/version, source hash, and char span) plus optional ASR
metadata in its JSON metadata only.
"""

from __future__ import annotations

from collections.abc import Mapping

from ...domain.transcript import TurnSpec
from ...research.linking import ExchangeSpec
from ..base import QA_CONTEXT_KEY, TRANSCRIPT_STRATEGY_NAME, PlannedChunk
from .transcript_budget import split_to_budget
from .transcript_lineage import ChunkLineage, attach_asr_metadata
from .transcript_options import TranscriptOptions
from .transcript_windows import pack_window_ranges


def positioned_chunks(
    turns: list[TurnSpec],
    exchanges: list[ExchangeSpec],
    starts: list[int],
    warnings: list[str],
    config: Mapping[str, object] | None = None,
    *,
    lineage: ChunkLineage | None = None,
    turn_metadata: Mapping[int, Mapping[str, object]] | None = None,
    options: TranscriptOptions | None = None,
    header: str = "",
) -> list[tuple[int, list[PlannedChunk]]]:
    """Chunk groups keyed by their first turn's position (document order)."""
    spans = _char_spans(turns)
    meta = turn_metadata or {}
    opts = options or TranscriptOptions()
    groups, order = _exchange_groups(turns, exchanges)
    out = _qa_chunk_groups(groups, order, exchanges, starts, warnings, config, spans, lineage, meta)
    out.extend(
        _window_chunk_groups(
            turns, groups, starts, warnings, config, spans, lineage, meta, opts, header
        )
    )
    return out


def _char_spans(turns: list[TurnSpec]) -> dict[int, tuple[int, int]]:
    """Per-turn char spans matching reconstruct_turns' canonical text."""
    spans: dict[int, tuple[int, int]] = {}
    offset = 0
    for turn in turns:
        line = f"{turn.speaker}: {turn.text}"
        spans[turn.seq] = (offset, offset + len(line))
        offset += len(line) + 1
    return spans


def _exchange_groups(
    turns: list[TurnSpec], exchanges: list[ExchangeSpec]
) -> tuple[dict[int, list[TurnSpec]], list[int]]:
    """Group turns by their (first-claiming) exchange, in first-appearance order.

    cross_ref linking can share question seqs between exchanges; first claim
    wins so chunks never overlap.
    """
    owner: dict[int, int] = {}
    for exchange in exchanges:
        for seq in (*exchange.q_unit_seqs, *exchange.a_unit_seqs):
            owner.setdefault(seq, exchange.seq)
    by_seq = {turn.seq: turn for turn in turns}
    groups: dict[int, list[TurnSpec]] = {}
    order: list[int] = []
    for turn in turns:
        exchange_seq = owner.get(turn.seq)
        if exchange_seq is None:
            continue
        if exchange_seq not in groups:
            groups[exchange_seq] = []
            order.append(exchange_seq)
        groups[exchange_seq].append(by_seq[turn.seq])
    return groups, order


def _qa_chunk_groups(
    groups: dict[int, list[TurnSpec]],
    order: list[int],
    exchanges: list[ExchangeSpec],
    starts: list[int],
    warnings: list[str],
    config: Mapping[str, object] | None,
    spans: dict[int, tuple[int, int]],
    lineage: ChunkLineage | None,
    turn_metadata: Mapping[int, Mapping[str, object]],
) -> list[tuple[int, list[PlannedChunk]]]:
    """One budget-bounded chunk group per exchange, each part carrying qa_context."""
    by_seq = {exchange.seq: exchange for exchange in exchanges}
    out: list[tuple[int, list[PlannedChunk]]] = []
    for exchange_seq in order:
        subset = groups[exchange_seq]
        exchange = by_seq[exchange_seq]
        question = " ".join(turn.text for turn in subset if turn.seq in set(exchange.q_unit_seqs))
        parts = split_to_budget(subset, warnings, config)
        chunks: list[PlannedChunk] = []
        for k, part in enumerate(parts):
            exchange_id = f"exchange-{exchange_seq:04d}"
            if k:
                exchange_id = f"{exchange_id}-part{k + 1}"
            metadata = _qa_metadata(exchange, part, question, exchange_id)
            chunks.append(_planned(part, starts, metadata, spans, lineage, turn_metadata))
        out.append((subset[0].seq, chunks))
    return out


def _qa_metadata(
    exchange: ExchangeSpec, part: list[TurnSpec], question: str, exchange_id: str
) -> dict[str, object]:
    return {
        "strategy": TRANSCRIPT_STRATEGY_NAME,
        "grouping": "qa",
        "turn_seqs": [turn.seq for turn in part],
        QA_CONTEXT_KEY: {
            "question": question,
            "participants": sorted({turn.speaker for turn in part}),
            "exchange_id": exchange_id,
        },
    }


def _window_chunk_groups(
    turns: list[TurnSpec],
    groups: dict[int, list[TurnSpec]],
    starts: list[int],
    warnings: list[str],
    config: Mapping[str, object] | None,
    spans: dict[int, tuple[int, int]],
    lineage: ChunkLineage | None,
    turn_metadata: Mapping[int, Mapping[str, object]],
    options: TranscriptOptions,
    header: str,
) -> list[tuple[int, list[PlannedChunk]]]:
    """Facilitator-less leftovers -> word-band windows WITHOUT qa_context."""
    claimed = {turn.seq for subset in groups.values() for turn in subset}
    leftover = [turn for turn in turns if turn.seq not in claimed]
    if not leftover:
        return []
    header_words = len(header.split()) if header else 0
    ranges = pack_window_ranges(leftover, options, header_words=header_words)
    out: list[tuple[int, list[PlannedChunk]]] = []
    for start_idx, end_idx in ranges:
        subset = leftover[start_idx:end_idx]
        metadata: dict[str, object] = {
            "strategy": TRANSCRIPT_STRATEGY_NAME,
            "grouping": "turns",
            "turn_seqs": [turn.seq for turn in subset],
        }
        parts = split_to_budget(subset, warnings, config)
        out.append(
            (
                subset[0].seq,
                [
                    _planned(
                        part,
                        starts,
                        dict(metadata),
                        spans,
                        lineage,
                        turn_metadata,
                        header=header,
                    )
                    for part in parts
                ],
            )
        )
    return out


def reconstruct_turns(turns: list[TurnSpec]) -> tuple[str, list[int]]:
    """Canonical 'Speaker: text' reconstruction + per-turn start line (0-based)."""
    lines: list[str] = []
    starts: list[int] = []
    for turn in turns:
        starts.append(len(lines))
        lines.append(f"{turn.speaker}: {turn.text}")
    return "\n".join(lines), starts


def _planned(
    part: list[TurnSpec],
    starts: list[int],
    metadata: dict[str, object],
    spans: dict[int, tuple[int, int]],
    lineage: ChunkLineage | None,
    turn_metadata: Mapping[int, Mapping[str, object]],
    header: str = "",
) -> PlannedChunk:
    first, last = part[0], part[-1]
    body = "\n".join(f"{turn.speaker}: {turn.text}" for turn in part)
    text = f"{header}\n{body}" if header else body
    start, end = spans.get(first.seq, (None, None))[0], spans.get(last.seq, (None, None))[1]
    if header:
        metadata["context_header"] = header
    if lineage is not None:
        metadata.update(
            {
                "parser_id": lineage.parser_id,
                "parser_name": lineage.parser_id,
                "parser_version": lineage.parser_version,
                "source_hash": lineage.source_hash,
                "parser_format": lineage.format_name,
                "source_start_char": start,
                "source_end_char": end,
            }
        )
    attach_asr_metadata(part, turn_metadata, metadata)
    return PlannedChunk(
        text=text,
        index=0,  # re-indexed by the strategy in document order
        metadata=metadata,
        source_type="text",
        start_line=starts[first.seq] + 1,
        end_line=starts[last.seq] + 1 + last.text.count("\n"),
        source_start_char=start,
        source_end_char=end,
    )
