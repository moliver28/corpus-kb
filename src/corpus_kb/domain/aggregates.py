"""Domain aggregates using the eventsourcing library.

Each aggregate encapsulates state and emits events via the @event decorator.
The eventsourcing library handles versioning, snapshotting, and persistence.

Event flow:
    Command → Aggregate method (@event) → Event emitted → app.save() → Event store

Projections subscribe to events and update read models (documents, chunks, vectors).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from eventsourcing.domain import Aggregate, event

# ============================================================================
# Document Aggregate
# ============================================================================


@dataclass
class Document(Aggregate):
    """Aggregate root for an ingested document.

    Events:
        Ingested: fired on creation (source, source_type, title, metadata)
        ChunksAdded: fired when chunks are added (tenant_id, chunk_count, chunk_texts)
        Deleted: fired when document is deleted
    """

    tenant_id: UUID
    source: str
    source_type: str = "text"
    chunk_count: int = 0
    file_size: int | None = None
    file_hash: str | None = None
    content_sha: str | None = None
    language: str | None = None
    title: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)

    @event("Ingested")
    def __init__(
        self,
        tenant_id: UUID,
        source: str,
        source_type: str = "text",
        file_size: int | None = None,
        file_hash: str | None = None,
        language: str | None = None,
        title: str | None = None,
        metadata: dict[str, object] | None = None,
        content_sha: str | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.source = source
        self.source_type = source_type
        self.file_size = file_size
        self.file_hash = file_hash
        self.content_sha = content_sha
        self.language = language
        self.title = title
        self.metadata = metadata or {}
        self.chunk_count = 0

    @event("ChunksAdded")
    def add_chunks(
        self,
        tenant_id: UUID,
        chunk_count: int,
        chunk_texts: list[str],
    ) -> None:
        """Add chunks to the document. Projection handles embedding.

        ``tenant_id`` is stamped into the event payload (issue #143, the
        same serialization the turn/exchange batches use): frozen events
        never lose tenancy, so a foreign tenant's chunk event is skipped
        by the projection drain instead of failing its FK 20 times.
        Events persisted before this stamp have no ``tenant_id``; the
        drain treats those as the draining tenant's (the old behavior).
        """
        self.chunk_count += chunk_count

    @event("TurnsParsed")
    def add_turn_batch(
        self,
        tenant_id: UUID,
        turns: list[dict[str, object]],
        replace: bool = False,
    ) -> None:
        """Record one BATCH of parsed transcript turns (todo-11 (a)).

        Payloads carry text_sha256 refs + speaker/role, never full turn text
        (the text lives in the immutable content-addressed store). Batches are
        capped so no single event can blow the payload budget.

        ``replace`` rides the FIRST batch of a re-transcription (issue #363):
        the projector drops the document's derived unit and exchange rows
        before it stores this batch, so the re-parse replaces the old rows
        exactly — including any tail beyond the new seq range.
        """
        if not 0 < len(turns) <= 50:
            raise ValueError(f"turn batch must be 1..50 turns, got {len(turns)}")
        for turn in turns:
            if not turn.get("text_sha256"):
                raise ValueError("turn payload missing text_sha256 reference")
            turn["tenant_id"] = str(tenant_id)
        self.turn_count = getattr(self, "turn_count", 0) + len(turns)

    @event("Reingested")
    def reingest(
        self,
        tenant_id: UUID,
        source: str,
        source_type: str,
        file_size: int | None,
        file_hash: str | None,
        metadata: dict[str, object],
        replace: bool = False,
        content_sha: str | None = None,
    ) -> None:
        """Re-state the document facts on a re-ingest of the same source.

        One stream per source (issue #363): the reused aggregate appends this
        fact so the documents read row carries the new parse's facts (hash,
        size, metadata) without a second row or a second stream.

        ``replace=True`` marks a re-transcription (close-out F-2): the
        projector drops the document's derived rows on THIS event, so the
        marker does not depend on a TurnsParsed batch existing — a re-parse
        that yields zero turns still clears the old units. Older streams
        without the field default to False (no drop).
        """
        self.source = source
        self.source_type = source_type
        self.file_size = file_size
        self.file_hash = file_hash
        if content_sha is not None:
            self.content_sha = content_sha
        self.metadata = metadata

    @event("ExchangesLinked")
    def add_exchange_batch(self, tenant_id: UUID, exchanges: list[dict[str, object]]) -> None:
        """Record one batch of exchange links; corrections are NEW events."""
        if not 0 < len(exchanges) <= 100:
            raise ValueError(f"exchange batch must be 1..100, got {len(exchanges)}")
        for exchange in exchanges:
            exchange["tenant_id"] = str(tenant_id)
        self.exchange_count = getattr(self, "exchange_count", 0) + len(exchanges)

    @event("Deleted")
    def delete(self) -> None:
        """Mark document as deleted."""
        self._deleted = True


# ============================================================================
# Entity Aggregate
# ============================================================================


@dataclass
class Entity(Aggregate):
    """Aggregate for a knowledge graph entity (function, class, concept, etc.).

    Events:
        Created: fired on creation (name, entity_type, metadata)
    """

    tenant_id: UUID
    name: str
    entity_type: str = "concept"
    metadata: dict[str, object] = field(default_factory=dict)

    @event("Created")
    def __init__(
        self,
        tenant_id: UUID,
        name: str,
        entity_type: str = "concept",
        metadata: dict[str, object] | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.name = name
        self.entity_type = entity_type
        self.metadata = metadata or {}


# ============================================================================
# Relation Aggregate
# ============================================================================


@dataclass
class Relation(Aggregate):
    """Aggregate for a knowledge graph relation (edge between entities).

    Events:
        Created: fired on creation (source_entity_id, target_entity_id, relation_type)
    """

    tenant_id: UUID
    source_entity_id: UUID
    target_entity_id: UUID
    relation_type: str = "related_to"
    weight: float = 1.0
    metadata: dict[str, object] = field(default_factory=dict)

    @event("Created")
    def __init__(
        self,
        tenant_id: UUID,
        source_entity_id: UUID,
        target_entity_id: UUID,
        relation_type: str = "related_to",
        weight: float = 1.0,
        metadata: dict[str, object] | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.source_entity_id = source_entity_id
        self.target_entity_id = target_entity_id
        self.relation_type = relation_type
        self.weight = weight
        self.metadata = metadata or {}
