"""Stall guards: a frozen checkpoint with a busy reader backs off.

Both projection loops count passes that leave the checkpoint unchanged.
At the fifth such pass they log a warning and sleep the backoff instead
of spinning at 100% of a core. These tests freeze the checkpoint, keep
the reader busy only once the guard is due, and record the sleep call by
raising CancelledError from it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest

import corpus_kb.projections.documents_projection as documents_projection
import corpus_kb.projections.embed_projection as embed_projection
from corpus_kb.domain.models import DEFAULT_TENANT_ID
from corpus_kb.projections.documents_projection import DocumentsProjection
from corpus_kb.projections.embed_projection import EmbedChunksProjection
from corpus_kb.projections.event_reader import DomainNotification

TENANT = DEFAULT_TENANT_ID
STALL_PASSES = 5


class _FrozenCheckpoint:
    """Always reports the same cursor: the stall the guard exists for."""

    async def get_checkpoint(self, _name: str, _tenant_id: Any) -> dict[str, int]:
        return {"last_sequence": 7}


class _LateBusyReader:
    """Empty reads until the guard is due, then one notification forever."""

    def __init__(self) -> None:
        self.calls = 0

    async def read_since(self, last_sequence: int, limit: int = 200) -> list[DomainNotification]:
        self.calls += 1
        if self.calls <= STALL_PASSES:
            return []
        event = SimpleNamespace(timestamp=0, tenant_id=TENANT, metadata={})
        return [
            DomainNotification(
                notification_id=last_sequence + 1,
                originator_id=str(uuid4()),
                originator_version=1,
                topic="corpus_kb.domain.aggregates:Document.Ingested",
                event=event,
            )
        ]


class _NeverWake:
    """The idle wake never fires; the loop continues at once."""

    def consume(self) -> None:
        return None

    async def wait(self, timeout: float | None = None) -> bool:
        return False


def _record_backoff(seen: list[float]) -> Any:
    async def _sleep(seconds: float) -> None:
        seen.append(seconds)
        raise asyncio.CancelledError

    return _sleep


async def test_documents_projection_stall_guard_backs_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[float] = []
    monkeypatch.setattr(documents_projection, "get_write_wake", lambda: _NeverWake())
    monkeypatch.setattr(
        documents_projection, "asyncio", SimpleNamespace(sleep=_record_backoff(seen))
    )
    projection = DocumentsProjection(
        pool=None,
        checkpoint=cast("Any", _FrozenCheckpoint()),
        dlq=cast("Any", None),
        gateway=cast("Any", object()),
    )
    reader = _LateBusyReader()
    task = asyncio.create_task(projection.run(TENANT, reader))
    with pytest.raises(asyncio.CancelledError):
        await task
    assert seen == [documents_projection.ERROR_BACKOFF_SECONDS]
    assert reader.calls == STALL_PASSES + 1
    assert "stalled at cursor 7" in caplog.text


async def test_embed_projection_stall_guard_backs_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[float] = []
    monkeypatch.setattr(embed_projection, "get_write_wake", lambda: _NeverWake())
    monkeypatch.setattr(embed_projection, "asyncio", SimpleNamespace(sleep=_record_backoff(seen)))
    projection = EmbedChunksProjection(
        pool=None,
        embedder=cast("Any", SimpleNamespace(model="stub-model")),
        checkpoint=cast("Any", _FrozenCheckpoint()),
        dlq=cast("Any", None),
        gateway=cast("Any", object()),
    )
    reader = _LateBusyReader()
    task = asyncio.create_task(projection.run(TENANT, reader))
    with pytest.raises(asyncio.CancelledError):
        await task
    assert seen == [5.0]
    assert reader.calls == STALL_PASSES + 1
    assert "stalled at cursor 7" in caplog.text
