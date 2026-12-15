"""A declined projection event must still advance the drain cursor.

`process_event` records the checkpoint only on its own success path, so an
event the projection declines (foreign event type, empty payload, unknown
aggregate) carrying the highest notification_id is re-delivered by the
strict greater-than read forever — pinning one CPU core per projection on
an otherwise idle server (the idle-burn half of #775).
"""

import asyncio
import types
import uuid
from datetime import UTC, datetime

from corpus_kb.projections._drain import dispatch_notification
from corpus_kb.projections.event_reader import DomainNotification


class _Checkpoint:
    def __init__(self) -> None:
        self.updates: list[int] = []

    async def update_checkpoint(
        self,
        projection_name: str,
        tenant_id: uuid.UUID,
        event_id: uuid.UUID,
        timestamp: datetime,
        notification_id: int,
    ) -> None:
        self.updates.append(notification_id)


def test_declined_event_advances_cursor() -> None:
    cp = _Checkpoint()
    tenant = uuid.uuid4()
    declined: list[str] = []

    async def process_event(
        tenant_id, event_id, event_type, payload, timestamp, *, last_sequence=None
    ):
        declined.append(event_type)

    notification = DomainNotification(
        notification_id=7,
        originator_id=str(uuid.uuid4()),
        originator_version=1,
        topic="corpus_kb.domain.document:Document.Ingested",
        event=types.SimpleNamespace(
            tenant_id=tenant,
            timestamp=datetime(2026, 12, 15, tzinfo=UTC),
        ),
    )
    asyncio.run(dispatch_notification(notification, tenant, cp, "embed-projection", process_event))
    assert declined == ["Ingested"]
    assert cp.updates == [7]
