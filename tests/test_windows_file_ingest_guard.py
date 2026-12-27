"""Windows file-ingest server-death guard (issue #775).

Issue #775 reports that one file ingest kills the master server on
Windows (sync: connection reset; async: accepted then the process
vanishes within seconds) while text ingest keeps working. The traceback
is absent and the process exits silently. The one Python-level kill
mechanism that matches is a non-``Exception`` ``BaseException``
(``SystemExit(127)``) escaping the background ingest task: asyncio
re-raises it out of the event loop and the server process exits with the
code and no traceback.

These tests patch ``sys.platform`` to ``"win32"`` (issue #671 precedent:
the branch is platform-switched, so every runner exercises it) and force
the pipeline to raise the suspect failure on win32:

* a WinError-class ``OSError`` (PermissionError winerror 32, sharing
  violation) must degrade to a typed 500 envelope;
* a ``SystemExit(127)`` must degrade to the typed envelope on the sync
  branch and to an honest failed run on the async branch, never escape
  the worker;
* the master health endpoint (``/api/doctor``, the plugin's readiness
  probe) must still answer after a failed file ingest.

The failure is injected at the ``off_loop`` CPU stage seam
(``pipeline.plan.resolve_and_build``), so the real pipeline entry,
worker-thread hop, route adapter, run registry, and error path all run.
"""

from __future__ import annotations

import asyncio
import errno
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

import corpus_kb.api.research_http as research_http
import corpus_kb.handlers.command_handler as command_handler_module
import corpus_kb.tools.doctor_tools as doctor_tools
import corpus_kb.tools.pipeline.plan as pipeline_plan
from corpus_kb.api.http import create_http_app
from corpus_kb.handlers.command_handler import CommandHandler
from corpus_kb.tools.ingest_runs import ingest_run_status, start_ingest_run


def _sharing_violation() -> PermissionError:
    """A WinError-32-class OSError (file locked by another handle)."""
    exc = PermissionError(
        errno.EACCES,
        "The process cannot access the file because it is being used by another process",
    )
    exc.winerror = 32
    return exc


def _markdown_file(tmp_path: Path) -> Path:
    target = tmp_path / "notes.md"
    target.write_text("# Alpha\n\nA small markdown document.\n", encoding="utf-8")
    return target


def _force_win32_failure(monkeypatch: pytest.MonkeyPatch, failure: BaseException) -> None:
    """Make the pipeline's CPU stage raise ``failure`` only on win32."""

    def dodgy_stage(*_args: Any, **_kwargs: Any) -> Any:
        if sys.platform == "win32":
            raise failure
        raise AssertionError("pipeline stage should only fail on the mocked win32 platform")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(pipeline_plan, "resolve_and_build", dodgy_stage)


def _install_sync_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    handler = CommandHandler(None, object())
    monkeypatch.setattr(
        command_handler_module,
        "get_command_handler",
        lambda *_args, **_kwargs: handler,
    )


def _stub_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_pool() -> object:
        return object()

    monkeypatch.setattr(research_http, "research_pool", fake_pool)


def _stub_doctor(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_snapshot(_config: object) -> dict[str, object]:
        return {"status": "success", "result": {"ok": True}}

    monkeypatch.setattr(doctor_tools, "doctor_snapshot", fake_snapshot)


def test_windows_file_ingest_winerror_degrades_to_typed_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A WinError-class OSError on win32 answers the taxonomy 500."""
    target = _markdown_file(tmp_path)
    _force_win32_failure(monkeypatch, _sharing_violation())
    _install_sync_handler(monkeypatch)

    response = TestClient(create_http_app()).post(
        "/api/ingest/file", json={"file_path": str(target)}
    )

    assert response.status_code == 500
    body = response.json()
    assert body["status"] == "error"
    assert body["error_type"] == "internal_error"
    assert "being used by another process" in body["error"]


def test_windows_file_ingest_system_exit_degrades_to_typed_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SystemExit(127) inside the sync file pipeline never escapes the route."""
    target = _markdown_file(tmp_path)
    _force_win32_failure(monkeypatch, SystemExit(127))
    _install_sync_handler(monkeypatch)

    response = TestClient(create_http_app()).post(
        "/api/ingest/file", json={"file_path": str(target)}
    )

    assert response.status_code == 500
    body = response.json()
    assert body["status"] == "error"
    assert body["error_type"] == "internal_error"
    assert "SystemExit" in body["error"]
    assert "127" in body["error"]


def test_windows_async_file_ingest_system_exit_marks_run_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The background run records failed + reason; the server keeps serving."""
    target = _markdown_file(tmp_path)
    _force_win32_failure(monkeypatch, SystemExit(127))
    _stub_pool(monkeypatch)

    with TestClient(create_http_app()) as client:
        accepted = client.post(
            "/api/ingest/file", json={"file_path": str(target), "wait": False}
        )
        assert accepted.status_code == 200
        payload = accepted.json()
        assert payload["status"] == "accepted"
        run_id = str(payload["run_id"])

        report: dict[str, Any] = {}
        for _ in range(200):
            poll = client.get(f"/api/ingest/runs/{run_id}")
            assert poll.status_code == 200
            report = poll.json()
            if report["state"] in ("succeeded", "failed"):
                break
            time.sleep(0.01)

        assert report["state"] == "failed"
        result = report["result"]
        assert result["status"] == "error"
        assert "SystemExit" in result["message"]
        assert "127" in result["message"]


def test_master_health_endpoint_answers_after_failed_file_ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the failed file ingest the master still answers /api/doctor."""
    target = _markdown_file(tmp_path)
    _force_win32_failure(monkeypatch, SystemExit(127))
    _install_sync_handler(monkeypatch)
    _stub_doctor(monkeypatch)

    with TestClient(create_http_app()) as client:
        failed = client.post("/api/ingest/file", json={"file_path": str(target)})
        assert failed.status_code == 500
        assert failed.json()["status"] == "error"

        health = client.get("/api/doctor")
        assert health.status_code == 200
        assert health.json() == {"status": "success", "result": {"ok": True}}


@pytest.mark.asyncio
async def test_start_ingest_run_isolates_system_exit_and_keeps_polling() -> None:
    """The shared run boundary records SystemExit as a failed run, no escape."""

    async def crashing() -> dict[str, Any]:
        raise SystemExit(127)

    accepted = await start_ingest_run(crashing)
    run_id = str(accepted["run_id"])
    report: dict[str, Any] = {}
    for _ in range(200):
        await asyncio.sleep(0.01)
        report = await ingest_run_status(run_id)
        if report["state"] == "failed":
            break
    assert report["state"] == "failed"
    assert report["result"]["status"] == "error"
    assert "SystemExit" in report["result"]["message"]
    assert "127" in report["result"]["message"]


@pytest.mark.asyncio
async def test_file_ingest_cancellation_still_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled file ingest still raises CancelledError (not an envelope)."""
    from corpus_kb.tools.ingest_tools import ingest_file

    target = _markdown_file(tmp_path)
    _force_win32_failure(monkeypatch, asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await ingest_file(str(target), object())
