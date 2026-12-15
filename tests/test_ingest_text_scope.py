"""POST /api/ingest/text carries the wire ``scope`` into the pipeline.

Text ingest ignored the ``scope`` surface param entirely, so text documents
could never link to a research project — unlike file ingest, which resolves
and registers scope the same way. Regression tests for that parity.
"""

import asyncio

import pytest

from corpus_kb.api import _ingest_async
from corpus_kb.domain.models import IngestTextCommand
from corpus_kb.tools.ingest_common import ingest_text


def test_ingest_text_command_accepts_scope() -> None:
    cmd = IngestTextCommand(text="hello", source="note.md", scope="study-a")
    assert cmd.scope == "study-a"


def test_async_ingest_text_forwards_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    async def fake_ingest_text(text: str, pool: object, **kwargs: object) -> dict[str, object]:
        seen.update(kwargs)
        return {"status": "accepted"}

    monkeypatch.setattr(
        "corpus_kb.tools.ingest_common.ingest_text", fake_ingest_text, raising=True
    )
    asyncio.run(
        _ingest_async.async_ingest_text({"text": "hello", "scope": "study-a"}, pool=None)
    )
    assert seen.get("scope") == "study-a"


def test_ingest_text_resolves_scope_to_project(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    async def fake_resolve(
        store: object, tenant_id: str, *, scope: object = None, project_id: object = None
    ) -> str | None:
        seen["scope"] = scope
        return "pid-1"

    async def fake_run_pipeline(*args: object, **kwargs: object) -> dict[str, object]:
        seen["project_id"] = kwargs.get("project_id")
        return {"status": "success"}

    monkeypatch.setattr(
        "corpus_kb.tools.scope_tools.resolve_ingest_project_id", fake_resolve, raising=True
    )
    monkeypatch.setattr(
        "corpus_kb.tools.ingest_common.run_pipeline", fake_run_pipeline, raising=True
    )
    result = asyncio.run(ingest_text("hello", object(), scope="study-a"))
    assert seen == {"scope": "study-a", "project_id": "pid-1"}
    assert result == {"status": "success"}
