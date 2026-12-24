"""Research-ingest envelope helpers (W8-2 split of research_handler.py).

The batch helpers and the degraded-note machinery live here so
research_handler.py stays under its size ceiling; the producers
(:func:`ResearchHandler.ingest_transcript`, :func:`ingest_path`) import
them. Reasons reuse the search family's vocabulary where it fits
(``no-embedder``) and name the research-specific impairments exactly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from uuid import UUID

from eventsourcing.persistence import IntegrityError

from corpus_kb.domain.aggregates import Document
from corpus_kb.errors import ConflictError, CorpusError
from corpus_kb.handlers.query_integrity import REASON_NO_EMBEDDER
from corpus_kb.rag.embedder_usage import UsageTally, embed_usage_section
from corpus_kb.research.dynamic_ingest import IngestDecision
from corpus_kb.research.linking import ExchangeSpec
from corpus_kb.research.roles import speaker_role_basis
from corpus_kb.research.transcript_parser import (
    PARSER_ID,
    PARSER_VERSION,
    ParsedTranscript,
)

__all__ = [
    "MAX_EXCHANGES_PER_EVENT",
    "MAX_TURNS_PER_EVENT",
    "REASON_RESEARCH_EMBEDDER_ABSTAINS",
    "REASON_ZERO_EMBED_FALLBACK",
    "aggregate_degraded",
    "batches",
    "error_entry",
    "link_embed_health",
    "mint_or_reingest",
    "save_conflict",
    "transcript_metadata",
    "transcript_result",
    "zero_degraded",
]

# W8-2: the link embeds came back as the degraded zero-vector marker, so
# the cross_ref similarity ran on unusable vectors (adjacency fallback).
REASON_ZERO_EMBED_FALLBACK = "zero-embed-fallback"

# W8-2: the cycle receipt's reason when the research embedder config would
# abstain on every embedding (the embedder_check verdict).
REASON_RESEARCH_EMBEDDER_ABSTAINS = "research-embedder-abstains"

# The per-event batch caps: one event carries at most this many turn /
# exchange payloads (the event store's bounded-payload rule).
MAX_TURNS_PER_EVENT = 50
MAX_EXCHANGES_PER_EVENT = 100


def transcript_metadata(
    project_id: UUID | None,
    title: str | None,
    file_path: Path,
    decision: IngestDecision,
    parsed: ParsedTranscript,
    role_mapping: object,
) -> dict[str, Any]:
    """The transcript document's metadata dict (the run metadata Wave 7 reads)."""
    return {
        "project_id": str(project_id) if project_id else None,
        "title": title or file_path.stem,
        "source_hash": decision.file_sha256,
        "parser_name": PARSER_ID,
        "parser_version": PARSER_VERSION,
        "parser_format": parsed.format_name,
        "parse_quality": parsed.parse_quality,
        "project_name": title or file_path.stem,
        "role_basis": speaker_role_basis(parsed.turns),
        "role_mapping": role_mapping,
    }


def mint_or_reingest(
    doc: Document | None,
    *,
    tenant_id: UUID,
    file_path: Path,
    file_hash: str,
    metadata: dict[str, Any],
    turns: list,
    exchanges: list[ExchangeSpec],
) -> Document:
    """Mint the Document on a first ingest; reingest a reused stream.

    The replace marker rides the Reingested event (close-out F-2): it is
    the guaranteed-first event of a reused stream, so the projector drops
    the old derived rows even when the new parse yields zero turns and
    emits no TurnsParsed batch. The turn/exchange batches ride both paths.
    """
    if doc is None:
        doc = Document(
            tenant_id=tenant_id,
            source=str(file_path.resolve()),
            source_type="transcript",
            file_size=file_path.stat().st_size,
            file_hash=file_hash,
            metadata=metadata,
        )
    else:
        doc.reingest(
            tenant_id=tenant_id,
            source=str(doc.source),
            source_type="transcript",
            file_size=file_path.stat().st_size,
            file_hash=file_hash,
            metadata=metadata,
            replace=True,
        )
    for batch in batches(turns, MAX_TURNS_PER_EVENT):
        doc.add_turn_batch(tenant_id=tenant_id, turns=[turn.to_payload() for turn in batch])
    for batch in batches(exchanges, MAX_EXCHANGES_PER_EVENT):
        doc.add_exchange_batch(tenant_id=tenant_id, exchanges=[e.to_payload() for e in batch])
    return doc


def transcript_result(
    doc: Document,
    path: str,
    parsed: ParsedTranscript,
    exchanges: list[ExchangeSpec],
    decision: IngestDecision,
    validation_report: dict[str, Any] | None,
    embed_fn: Callable[[str], list[float]] | None,
    degraded_calls: int,
    usage_tally: UsageTally,
) -> dict[str, Any]:
    """The success envelope for one transcript ingest (W8-2 keys included).

    Advisory and calibrate both attach here (no stages ledger on the
    research path): the result dict IS the run metadata Wave 7 reads.
    """
    result: dict[str, Any] = {
        "status": "success",
        "doc_id": str(doc.id),
        "path": path,
        "n_turns": len(parsed.turns),
        "n_exchanges": len(exchanges),
        "source_type": decision.source_type,
        "parse_quality": parsed.parse_quality,
        "file_sha256": decision.file_sha256,
    }
    if validation_report is not None:
        result["validation"] = validation_report
    # W8-2: the degraded key family (count + reasons). An unavailable
    # link embedder and degraded zero-vector link embeds are the two
    # recorded impairments; a healthy run carries the empty note.
    if embed_fn is None:
        result["degraded_excluded"] = {"count": 0, "reasons": [REASON_NO_EMBEDDER]}
    else:
        result["degraded_excluded"] = link_embed_health(degraded_calls)
    # Per-run token accounting (issue #198): the link embeds' spend,
    # only when the embedder reported it — otherwise the key stays
    # absent, never an invented zero. The tally arms only for
    # OllamaEmbedder, so the provider name is exact here.
    if usage_tally.usage is not None:
        result["token_usage"] = {"embed": embed_usage_section(usage_tally.usage, "ollama")}
    return result


def zero_degraded() -> dict[str, object]:
    """The clean degraded record: nothing was excluded, nothing impaired."""
    return {"count": 0, "reasons": []}


def link_embed_health(count: int) -> dict[str, object]:
    """The link-embed health note: the degraded-call count and its reason."""
    if count == 0:
        return zero_degraded()
    return {"count": count, "reasons": [REASON_ZERO_EMBED_FALLBACK]}


def aggregate_degraded(results: Iterable[dict[str, Any]]) -> dict[str, object]:
    """Fold the per-file degraded notes into the batch envelope's note."""
    count = 0
    reasons: set[str] = set()
    for entry in results:
        note = entry.get("degraded_excluded")
        if isinstance(note, dict):
            count += int(note.get("count", 0) or 0)
            raw = note.get("reasons")
            if isinstance(raw, (list, tuple)):
                reasons.update(str(reason) for reason in raw)
    return {"count": count, "reasons": sorted(reasons)}


def batches(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def save_conflict() -> ConflictError:
    """The taxonomy conflict for a lost same-source save race (close-out F-3)."""
    return ConflictError(
        "Another ingest of this source saved first. Retry the ingest.",
        remediation="Wait for the running ingest to finish. Then try again.",
    )


def error_entry(file_path: Path, exc: Exception) -> dict[str, Any]:
    """One batch error entry; one file's failure never aborts the batch.

    A raw stream-version conflict maps to the taxonomy's ConflictError.
    That is the same mapping the single-file path applies (issue #371).
    Typed failures carry their taxonomy class in ``error_type``. Other
    failures keep the plain entry shape.
    """
    if isinstance(exc, IntegrityError):
        exc = save_conflict()
    entry: dict[str, Any] = {"status": "error", "path": str(file_path), "error": str(exc)}
    if isinstance(exc, CorpusError):
        entry["error_type"] = exc.error_type
    return entry
