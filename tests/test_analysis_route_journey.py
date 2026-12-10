"""The route envelope's ``journey`` ladder receipt (issue #432).

The route handler attaches the doctor's ladder matrix to every answer.
These tests pin: the readable-state receipt, the honest skipped row on
an unreadable state, the ollama_ok derivation, and the hermetic
handler path every parity leg exercises.
"""

from __future__ import annotations

from typing import Any

import pytest

import corpus_kb.tools.analysis_route_journey as journey_module
from corpus_kb._setup.doctor_journey_state import JourneyState
from corpus_kb.tools.analysis_route_journey import attach_journey_receipt, journey_receipt

_QUESTION = "How do I find duplicate records in my corpus?"

_OLLAMA_CFG: dict[str, object] = {
    "embedding": {"provider": "ollama", "base_url": "http://localhost:11434"},
    "database": {"connection_string": "unused-dsn"},
}

_PGML_CFG: dict[str, object] = {
    "embedding": {"provider": "pgml"},
    "database": {"connection_string": "unused-dsn"},
}


def _no_env_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the DSN resolution to the config value, not the host env."""
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)


def _state() -> JourneyState:
    return JourneyState(chunks=5, vectors=5, labels=0, predictions=0, topics=0, dated_documents=5)


def _load_register() -> Any:
    from corpus_kb.analysis.method_register_loader import load_method_register

    return load_method_register({})


def _stub_state(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fake_state(_conn_str: str, _backend: str) -> JourneyState:
        return _state()

    monkeypatch.setattr(journey_module, "read_build_state", _fake_state)


async def test_readable_state_rides_the_doctor_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_state(monkeypatch)
    register = _load_register()
    receipt = await journey_receipt(_OLLAMA_CFG, register, route_degraded=False)
    assert [str(row["name"]) for row in receipt] == ["journey_state", "journey_next"]
    for row in receipt:
        assert set(row) == {"name", "status", "detail", "fix", "doc", "embedding_dimensions"}
        assert row["status"] in ("ok", "info")


async def test_unreadable_state_answers_one_honest_skipped_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_env_dsn(monkeypatch)
    receipt = await journey_receipt(_OLLAMA_CFG, _load_register(), route_degraded=False)
    assert len(receipt) == 1
    row = receipt[0]
    assert row["status"] == "skipped"
    assert "doctor" in str(row["detail"])


async def test_ollama_ok_follows_the_route(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, bool] = {}

    async def _fake_state(_conn_str: str, _backend: str) -> JourneyState:
        return _state()

    def _fake_checks(register: Any, state: Any, ollama_ok: bool) -> list[Any]:
        from corpus_kb._setup.doctor_checks import ResearchCheck

        seen["ollama_ok"] = ollama_ok
        return [ResearchCheck(name="journey_state", status="info", detail="x")]

    monkeypatch.setattr(journey_module, "read_build_state", _fake_state)
    monkeypatch.setattr(journey_module, "build_journey_checks", _fake_checks)
    await journey_receipt(_OLLAMA_CFG, _load_register(), route_degraded=True)
    assert seen["ollama_ok"] is False
    await journey_receipt(_OLLAMA_CFG, _load_register(), route_degraded=False)
    assert seen["ollama_ok"] is True
    await journey_receipt(_PGML_CFG, _load_register(), route_degraded=False)
    assert seen["ollama_ok"] is False


async def test_attach_sets_the_envelope_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_env_dsn(monkeypatch)
    envelope: dict[str, object] = {"status": "resolved"}
    await attach_journey_receipt(envelope, {}, _load_register(), route_degraded=False)
    rows = envelope["journey"]
    assert isinstance(rows, list)
    rows_list = list(rows)
    assert len(rows_list) == 1
    first = rows_list[0]
    assert isinstance(first, dict)
    assert first["status"] == "skipped"


async def test_handler_envelope_carries_the_receipt_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_env_dsn(monkeypatch)
    from corpus_kb.tools.analysis_route_tools import analysis_route

    envelope = await analysis_route(None, config={}, question=_QUESTION)
    rows = envelope["journey"]
    assert isinstance(rows, list)
    rows_list = list(rows)
    assert len(rows_list) >= 1
    first = rows_list[0]
    assert isinstance(first, dict)
    assert first["status"] == "skipped"
