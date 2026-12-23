"""CLI adapter pins for the route/reference/dedup-retro commands.

The op behavior lives in tools.route_tools (test_route_ops.py). These
tests drive the thin CLI adapter itself: the human and JSON emit, the
pool lifecycle with the typed-error path, the dispatch seam, and the
kwargs each command forwards.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from corpus_kb.cli import cli_route_tools as route_cli
from corpus_kb.errors import ProjectNotFoundError
from tests.cli_fakes import FakePool

TENANT = "00000000-0000-0000-0000-000000000001"


def _patch_cli_seams(monkeypatch: pytest.MonkeyPatch) -> FakePool:
    pool = FakePool()

    async def _open(_cfg: dict[str, object]) -> FakePool:
        return pool

    monkeypatch.setattr("corpus_kb.cli.cli_ingest._load_config", lambda: {"database": {}})
    monkeypatch.setattr("corpus_kb.cli.cli_ingest._open_pool", _open)
    return pool


def test_emit_json_prints_the_whole_envelope(capsys: pytest.CaptureFixture[str]) -> None:
    envelope: dict[str, object] = {"status": "success", "count": 2, "entries": [{"doc_id": "d1"}]}
    route_cli._emit(envelope, json_output=True)
    assert json.loads(capsys.readouterr().out) == envelope


def test_emit_human_prints_listed_keys_and_entry_rows(
    capsys: pytest.CaptureFixture[str],
) -> None:
    route_cli._emit(
        {
            "status": "success",
            "active_project_id": "p-1",
            "count": 3,
            "unlisted": "hidden",
            "entries": [
                {"doc_id": "d1", "action": "kept"},
                {"doc_id": "d2", "source_type": "transcript"},
                {"doc_id": "d3"},
                "not-a-row",
            ],
        },
        json_output=False,
    )
    out = capsys.readouterr().out
    assert "route: success" in out
    assert "  active_project_id: p-1" in out
    assert "  count: 3" in out
    assert "  - d1 kept" in out
    assert "  - d2 transcript" in out
    assert "  - d3 " in out.splitlines()
    assert "unlisted" not in out


def test_run_calls_the_shared_wrapper_and_closes_the_pool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pool = _patch_cli_seams(monkeypatch)
    seen: dict[str, object] = {}

    async def _handler(_pool: object, **kwargs: object) -> dict[str, object]:
        seen.update(kwargs)
        return {"status": "success", "count": 1}

    monkeypatch.setattr("corpus_kb.tools.route_tools.project_route", _handler)
    code = asyncio.run(
        route_cli._run("project_route", {"slug": "p-1"}, False, "corpus_kb.tools.route_tools")
    )
    assert code == route_cli.EXIT_OK
    assert seen == {"slug": "p-1"}
    assert pool.closed
    assert "route: success" in capsys.readouterr().out


def test_run_prints_the_typed_error_and_remediation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pool = _patch_cli_seams(monkeypatch)

    async def _handler(_pool: object, **_kwargs: object) -> dict[str, object]:
        raise ProjectNotFoundError("no such project", remediation="Create the project first.")

    monkeypatch.setattr("corpus_kb.tools.route_tools.project_route", _handler)
    code = asyncio.run(
        route_cli._run("project_route", {"slug": "missing"}, True, "corpus_kb.tools.route_tools")
    )
    out = capsys.readouterr().out
    assert code == route_cli.EXIT_FAILED
    assert "ERROR: no such project" in out
    assert "Create the project first." in out
    assert pool.closed


def test_dispatch_runs_through_the_shared_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def _run_sync(fn: Any) -> int:
        seen["fn"] = fn
        return 7

    monkeypatch.setattr("corpus_kb.cli.cli_ingest._run_sync", _run_sync)
    code = route_cli._dispatch("project_route", {"slug": None}, True)
    assert code == 7
    assert callable(seen["fn"])


def test_commands_forward_their_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object], bool]] = []

    def _dispatch(op: str, kwargs: dict[str, object], json_output: bool) -> int:
        calls.append((op, kwargs, json_output))
        return 0

    monkeypatch.setattr(route_cli, "_dispatch", _dispatch)
    assert route_cli.project_route(slug="p-1", tenant_id=TENANT, json_output=True) == 0
    assert route_cli.project_reference(slug="p-1", tenant_id=TENANT, json_output=True) == 0
    assert route_cli.dedup_retro(scope="p-1", tenant_id=TENANT, json_output=False) == 0
    assert calls == [
        ("project_route", {"slug": "p-1", "tenant_id": TENANT}, True),
        ("project_reference", {"slug": "p-1", "tenant_id": TENANT}, True),
        ("dedup_retro", {"scope": "p-1", "tenant_id": TENANT}, False),
    ]
