"""Routed-flow exit pins (momus round 2, P1).

The routed ``ingest-text`` flow must exit EXACTLY like the unrouted
command: 0 ingested, 1 failed (the text command's documented table) —
never the ``ingest`` files command's 2. Both flows share
:func:`text_result_exit`, so these pins hold for one mapping.
"""

from __future__ import annotations

import pytest

from corpus_kb.cli.cli_ingest_route import ingest_text_routed, text_result_exit


def _patch_send(monkeypatch: pytest.MonkeyPatch, result: dict) -> None:
    """Patch the client seam so one routed request answers ``result``."""
    import corpus_kb.socket_client as socket_client_module

    async def fake_send(route, method, params, *, timeout_s, token):
        return result

    monkeypatch.setattr(socket_client_module, "send_request", fake_send)


def _fake_route():
    from corpus_kb.socket_client import RouteTarget

    return RouteTarget(endpoint="endpoint", token="tok")


@pytest.mark.asyncio
async def test_routed_text_error_exits_1_not_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed pipeline envelope exits 1 — the text command's own table."""
    _patch_send(monkeypatch, {"status": "error", "error": "boom"})

    code = await ingest_text_routed(_fake_route(), "t", "s", "text", False, None)

    assert code == 1
    assert "ingest-text: error" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_routed_text_partial_exits_1_not_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Degraded ``partial`` embeddings exit 1, never the files command's 2."""
    _patch_send(
        monkeypatch,
        {"status": "partial", "document_id": "d", "chunk_count": 1, "entity_count": 0},
    )

    code = await ingest_text_routed(_fake_route(), "t", "s", "text", False, None)

    assert code == 1


@pytest.mark.asyncio
async def test_routed_text_success_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A success envelope exits 0 with the ingested line."""
    _patch_send(
        monkeypatch,
        {"status": "success", "document_id": "d", "chunk_count": 2, "entity_count": 3},
    )

    code = await ingest_text_routed(_fake_route(), "t", "s", "text", False, None)

    assert code == 0
    assert "ingested d: 2 chunks" in capsys.readouterr().out


def test_text_result_exit_mapping_matches_the_unrouted_table() -> None:
    """The shared mapping: success 0, everything else 1, plain and JSON."""
    for status, expected in (("success", 0), ("partial", 1), ("error", 1)):
        assert text_result_exit({"status": status}, json_output=False) == expected
    assert text_result_exit({"status": "success"}, json_output=True) == 0
    assert text_result_exit({"status": "error"}, json_output=True) == 1
    assert text_result_exit({"status": "partial"}, json_output=True) == 1


@pytest.mark.asyncio
async def test_unrouted_text_flow_shares_the_same_exit_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The unrouted command calls the SAME helper — drift is impossible."""
    import corpus_kb.cli.cli_ingest as cli_ingest_module
    import corpus_kb.cli.cli_ingest_route as route_module
    import corpus_kb.cli.cli_ingest_text as text_module
    import corpus_kb.tools.ingest_common as ingest_common_module

    seen: dict[str, object] = {}

    def fake_exit(result, json_output):
        seen["called_with"] = result.get("status")
        return 7  # a marker: the return value must come FROM the helper

    monkeypatch.setattr(cli_ingest_module, "_load_config", lambda: {})

    async def fake_open_pool(cfg):
        return _FakePool()

    monkeypatch.setattr(text_module, "_open_pool", fake_open_pool)
    monkeypatch.setattr(ingest_common_module, "ingest_text", _fake_ingest_text)
    monkeypatch.setattr(route_module, "text_result_exit", fake_exit)

    code = await text_module._ingest_text_flow("t", "s", "text", False, None)

    assert code == 7
    assert seen["called_with"] == "success"


class _FakePool:
    async def close(self) -> None:
        return None


async def _fake_ingest_text(text, pool, **_kwargs):
    return {"status": "success", "document_id": "d"}
