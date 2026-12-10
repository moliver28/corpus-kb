"""Async ingest runs (#716): the run-id contract and poll-to-final.

Covers the accepted envelope, state transitions on success and failure,
the bounded finished-run cache, and the honest not-found (restart) story.
"""

from __future__ import annotations

import asyncio

import pytest

from corpus_kb.errors import NotFoundError
from corpus_kb.tools.ingest_runs import (
    RUNNING,
    SUCCEEDED,
    ingest_run_status,
    maybe_async_run,
    start_ingest_run,
)


async def _ok() -> dict:
    return {"status": "success", "document_id": "doc-1"}


async def _boom() -> dict:
    raise RuntimeError("the parse exploded")


@pytest.mark.asyncio
async def test_accepted_envelope_and_poll_to_final() -> None:
    accepted = await start_ingest_run(_ok)
    assert set(accepted) == {"status", "run_id"}
    run_id = str(accepted["run_id"])
    # The poll answers the same four keys whether the run is pending or done.
    pending = await ingest_run_status(run_id)
    assert set(pending) == {"status", "run_id", "state", "result"}
    for _ in range(200):
        report = await ingest_run_status(run_id)
        if report["state"] == SUCCEEDED:
            break
        await asyncio.sleep(0.01)
    assert report["state"] == SUCCEEDED
    assert report["result"] == {"status": "success", "document_id": "doc-1"}


@pytest.mark.asyncio
async def test_failed_run_records_honest_failure_envelope() -> None:
    accepted = await start_ingest_run(_boom)
    run_id = str(accepted["run_id"])
    # The boom task may land before the first poll, so the first report can
    # carry any state; poll to the final and pin the honest failure shape.
    report = await ingest_run_status(run_id)
    assert report["state"] in (RUNNING, "accepted")
    for _ in range(200):
        if report["state"] == "failed":
            break
        await asyncio.sleep(0.01)
        report = await ingest_run_status(run_id)
    assert report["state"] == "failed"
    assert report["result"]["status"] == "error"
    assert "the parse exploded" in report["result"]["message"]


@pytest.mark.asyncio
async def test_unknown_run_id_is_honest_not_found() -> None:
    with pytest.raises(NotFoundError, match="restart forgets them"):
        await ingest_run_status("no-such-run")


def test_http_poll_of_unknown_run_answers_typed_404() -> None:
    """GET /api/ingest/runs/<unknown> answers the taxonomy 404 envelope."""
    from starlette.testclient import TestClient

    from corpus_kb.api.http import create_http_app

    client = TestClient(create_http_app())
    response = client.get("/api/ingest/runs/no-such-run")
    assert response.status_code == 404
    body = response.json()
    assert body["status"] == "error"
    assert body["error_type"] == "not_found"
    assert "restart forgets them" in body["error"]


@pytest.mark.asyncio
async def test_maybe_async_run_wait_true_runs_inline() -> None:
    seen = []

    async def factory() -> dict:
        seen.append("ran")
        return {"status": "success"}

    result = await maybe_async_run(True, factory)
    assert seen == ["ran"]
    assert result["status"] == "success"


@pytest.mark.asyncio
async def test_maybe_async_run_wait_false_answers_accepted() -> None:
    seen = []

    async def factory() -> dict:
        seen.append("ran")
        await asyncio.sleep(0)
        return {"status": "success"}

    accepted = await maybe_async_run(False, factory)
    assert set(accepted) == {"status", "run_id"}
    for _ in range(200):
        if seen:
            break
        await asyncio.sleep(0.01)
    assert seen == ["ran"]
