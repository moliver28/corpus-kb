"""DocumentsProjection — projects events into documents, chunks, entities, relations tables.

Document.Ingested → upsert into documents; Document.ChunksAdded → insert
into chunks (text only); Entity.Created → entities; Relation.Created →
relations. One transaction per event with the tenant context set (the
``SqlGateway`` scope: tenant GUC on Postgres, BEGIN..COMMIT on DuckDB).
Chunk rows get deterministic ids (uuid5 of document id + position), so
replays are idempotent.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.projections import documents_rows
from corpus_kb.projections._drain import (
    dispatch_notification,
    drain_sequence,
    legacy_owner_resolver,
)
from corpus_kb.projections._gateway import resolve_gateway
from corpus_kb.projections.checkpoint import CheckpointManager
from corpus_kb.projections.dlq import DLQHandler
from corpus_kb.projections.ids import deterministic_chunk_id
from corpus_kb.projections.wake import get_write_wake
from corpus_kb.storage.dialect import DUCKDB, POSTGRES, Dialect
from corpus_kb.storage.document_content_sha import upsert_projected_content_sha
from corpus_kb.storage.duckdb_gateway import DuckDbGateway
from corpus_kb.storage.gateway import SqlGateway

logger = logging.getLogger(__name__)

PROJECTION_NAME = "DocumentsProjection"

#: Seconds between retries after a loop error. A module constant like the
#: wake's idle period: a config leaf costs a lockstep row for a path that
#: only runs when the store is failing (design F4; tests shrink it).
ERROR_BACKOFF_SECONDS = 5.0


class DocumentsProjection:
    """Projects domain events into read-model tables."""

    def __init__(
        self,
        pool: asyncpg.Pool | SqlGateway | None,
        checkpoint: CheckpointManager,
        dlq: DLQHandler,
        gateway: SqlGateway | None = None,
    ) -> None:
        self._gateway = resolve_gateway(pool, gateway)
        self._dialect: Dialect = DUCKDB if isinstance(self._gateway, DuckDbGateway) else POSTGRES
        self._checkpoint = checkpoint
        self._dlq = dlq

    async def process_event(
        self,
        tenant_id: UUID,
        event_id: UUID,
        event_type: str,
        payload: dict[str, Any],
        event_timestamp: datetime,
        last_sequence: int | None = None,
    ) -> None:
        """Dispatch one event; ``last_sequence`` lands in the same checkpoint write."""
        try:
            if event_type == "Ingested":
                await self._project_document(tenant_id, payload)
            elif event_type == "ChunksAdded":
                await self._project_chunks(tenant_id, payload)
            elif event_type == "Created" and "entity_type" in payload:
                await self._project_entity(tenant_id, payload)
            elif event_type == "Created" and "source_entity_id" in payload:
                await self._project_relation(tenant_id, payload)

            await self._checkpoint.update_checkpoint(
                PROJECTION_NAME, tenant_id, event_id, event_timestamp, last_sequence
            )
        except Exception as exc:
            logger.error("DocumentsProjection failed: %s", exc)
            await self._dlq.record_failure(
                PROJECTION_NAME, tenant_id, event_id, event_type, str(exc)
            )

    async def catch_up(self, reader: Any, tenant_id: UUID) -> int:
        """Drain the sequence until quiescent (bounded passes); event count."""

        async def handle(notification: Any) -> None:
            await dispatch_notification(
                notification,
                tenant_id,
                self._checkpoint,
                PROJECTION_NAME,
                self.process_event,
                resolve_owner=legacy_owner_resolver(reader),
            )

        return await drain_sequence(reader, tenant_id, self._checkpoint, PROJECTION_NAME, handle)

    async def run(self, tenant_id: UUID, reader: Any) -> None:
        """Catch-up loop over the global notification_id sequence.

        Other tenants' events still advance the shared checkpoint, so no
        event is ever revisited or skipped. The loop waits on the write
        wake with a timeout instead of a fixed poll (design F4): an
        in-process write is seen within milliseconds, a quiet minute
        costs one pass, and a reader error backs off instead of ending
        the loop.
        """
        logger.info("DocumentsProjection started for tenant %s", tenant_id)
        wake = get_write_wake()
        stall_passes = 0
        last_cursor = -1

        while True:
            try:
                cp = await self._checkpoint.get_checkpoint(PROJECTION_NAME, tenant_id)
                last_sequence = int(cp["last_sequence"]) if cp and cp["last_sequence"] else 0
                if last_sequence == last_cursor:
                    stall_passes += 1
                else:
                    stall_passes = 0
                    last_cursor = last_sequence

                notifications = await reader.read_since(last_sequence, limit=200)
                if not notifications:
                    if await wake.wait():
                        wake.consume()
                    continue
                if stall_passes >= 5:
                    # A never-advancing checkpoint spins this loop at 100% of
                    # a core (the DocumentsProjection equivalent of the embed
                    # stall guard). Back off hard and surface it.
                    logger.warning(
                        "Projection %s stalled at cursor %s over %d busy passes; backing off",
                        PROJECTION_NAME,
                        last_sequence,
                        stall_passes,
                    )
                    await asyncio.sleep(ERROR_BACKOFF_SECONDS)

                for notification in notifications:
                    await dispatch_notification(
                        notification,
                        tenant_id,
                        self._checkpoint,
                        PROJECTION_NAME,
                        self.process_event,
                        resolve_owner=legacy_owner_resolver(reader),
                    )
            except Exception as exc:
                logger.error("DocumentsProjection loop error: %s", exc)
                await asyncio.sleep(ERROR_BACKOFF_SECONDS)

    async def _project_document(self, tenant_id: UUID, payload: dict[str, Any]) -> None:
        """Upsert into the documents table (title column, issue #222).

        A payload without a title never clears a stored one — the
        COALESCE mirrors the file_hash merge.
        """
        title = payload.get("title")
        content_sha = payload.get("content_sha")
        doc_id = str(payload.get("aggregate_id", ""))
        source = payload.get("source", "")
        async with self._gateway.transaction(str(tenant_id)) as tx:
            await tx.execute(
                """
                INSERT INTO documents
                (doc_id, tenant_id, source, source_type, file_size, file_hash,
                 language, metadata, title)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                ON CONFLICT (tenant_id, source) DO UPDATE SET
                    source_type = $4,
                    file_size = $5,
                    file_hash = COALESCE($6, documents.file_hash),
                    language = $7,
                    metadata = $8,
                    title = COALESCE($9, documents.title),
                    updated_at = NOW()
                """,
                doc_id,
                str(tenant_id),
                source,
                payload.get("source_type", "text"),
                payload.get("file_size"),
                payload.get("file_hash"),
                payload.get("language"),
                json.dumps(payload.get("metadata", {})),
                title if isinstance(title, str) else None,
            )
            if isinstance(content_sha, str) and content_sha:
                await upsert_projected_content_sha(
                    tx, str(tenant_id), str(source), doc_id, content_sha
                )

    async def _project_chunks(self, tenant_id: UUID, payload: dict[str, Any]) -> None:
        """Insert chunk rows with deterministic ids (fixes UUID(int=0) defect)."""
        chunk_texts = payload.get("chunk_texts", [])
        if not chunk_texts:
            return

        doc_id = str(payload.get("aggregate_id", ""))
        try:
            doc_uuid: UUID = UUID(doc_id)
        except ValueError:
            logger.error("ChunksAdded for non-UUID aggregate_id %r; skipping", doc_id)
            return

        async with self._gateway.transaction(str(tenant_id)) as tx:
            for i, text in enumerate(chunk_texts):
                await tx.execute(
                    """
                    INSERT INTO chunks
                    (chunk_id, tenant_id, doc_id, chunk_index, text)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (tenant_id, doc_id, chunk_index) DO NOTHING
                    """,
                    str(deterministic_chunk_id(doc_uuid, i)),
                    str(tenant_id),
                    doc_id,
                    i,
                    text,
                )

    async def _project_entity(self, tenant_id: UUID, payload: dict[str, Any]) -> None:
        """Insert into the entities table (body in documents_rows)."""
        await documents_rows.project_entity(self._gateway, tenant_id, payload)

    async def _project_relation(self, tenant_id: UUID, payload: dict[str, Any]) -> None:
        """Insert into the relations table (body in documents_rows)."""
        await documents_rows.project_relation(self._gateway, self._dialect, tenant_id, payload)


# Singleton

_docs_projection: DocumentsProjection | None = None


def get_documents_projection(
    pool: asyncpg.Pool | None = None,
) -> DocumentsProjection:
    global _docs_projection
    if _docs_projection is None:
        if pool is None:
            raise RuntimeError("DocumentsProjection requires an asyncpg pool")
        checkpoint = CheckpointManager(pool)
        dlq = DLQHandler(pool)
        _docs_projection = DocumentsProjection(pool, checkpoint, dlq)
    return _docs_projection


def set_documents_projection(proj: DocumentsProjection) -> None:
    global _docs_projection
    _docs_projection = proj


def reset_documents_projection() -> None:
    global _docs_projection
    _docs_projection = None
