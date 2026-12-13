"""Design F5(i): the tiered warm pass.

Tier 1 always: the move-A seam prewarms, the shared embedder client from
the F5(a) pool, the capability probes. Tier 2 only when a serving backend
lists the configured model: exactly one ping embed. Tier 3 never: no
pull, no corpus-kb-held weight load. The pass runs once, never raises,
and makes zero SQL reads (the F4 idle budget test proves the budget
holds with the pass present).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import corpus_kb.warm_pass as warm_pass
from corpus_kb.warm_pass import run_warm_pass, start_warm_pass, stop_warm_pass


class _FakeClient:
    """The serving-backend stand-in with call counters."""

    def __init__(self, models: list[str]) -> None:
        self.models = models
        self.list_calls = 0
        self.embed_calls = 0

    def list(self) -> Any:
        self.list_calls += 1
        rows = [{"model": name, "name": name} for name in self.models]
        return {"models": rows}

    def embed(self, **kwargs: Any) -> dict[str, Any]:
        self.embed_calls += 1
        return {"embeddings": [[0.0]]}


@pytest.fixture(autouse=True)
def _quiet_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    from corpus_kb import ollama_pool

    ollama_pool.reset_clients()


def _patch_pass(
    monkeypatch: pytest.MonkeyPatch,
    client: _FakeClient | None,
    probe_ids: set[str] | None = None,
) -> dict[str, int]:
    """Stub the pass's externals; count every seam touch."""
    counts = {"probes": 0}

    async def _probes() -> set[str]:
        counts["probes"] += 1
        return probe_ids or set()

    monkeypatch.setattr(warm_pass, "_installed_ids", _probes)
    monkeypatch.setattr(warm_pass, "_new_client", lambda url: client)
    return counts


async def test_tier_one_always_runs_client_and_probes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient(models=[])
    counts = _patch_pass(monkeypatch, client)
    report = await run_warm_pass({"embedding": {"base_url": "http://x:11434", "model": "m"}})
    assert counts["probes"] == 1
    assert client.list_calls == 1  # the serving-backend check
    assert client.embed_calls == 0  # model not listed: no ping embed
    assert report.tier2_ran is False
    assert report.errors == []


async def test_tier_two_pings_exactly_once_when_model_is_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient(models=["qwen3-embedding:4b", "other"])
    _patch_pass(monkeypatch, client)
    report = await run_warm_pass(
        {"embedding": {"base_url": "http://x:11434", "model": "qwen3-embedding:4b"}}
    )
    assert client.embed_calls == 1
    assert report.tier2_ran is True


async def test_backend_down_degrades_with_a_note_never_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _DownClient:
        def list(self) -> Any:
            raise ConnectionError("refused")

        def embed(self, **kwargs: Any) -> dict[str, Any]:  # pragma: no cover
            raise AssertionError("embed must not run when list fails")

    _patch_pass(monkeypatch, _DownClient())
    report = await run_warm_pass({"embedding": {"base_url": "http://x:11434", "model": "m"}})
    assert report.tier2_ran is False
    assert report.errors, "a dead backend must leave one honest note"


def test_tier_three_never_exists_no_pull_in_the_pass_source() -> None:
    """Law 2 source pin: the pass never calls a pull helper."""
    import inspect

    source = inspect.getsource(warm_pass)
    assert "pull_model" not in source
    assert ".pull(" not in source


async def test_start_warm_pass_creates_one_named_task_and_stop_cancels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = _patch_pass(monkeypatch, None)
    started = start_warm_pass({"embedding": {"base_url": "http://x", "model": "m"}})
    assert started is not None
    assert started.get_name() == warm_pass.TASK_NAME
    stopped = await stop_warm_pass(started)
    assert stopped is True
    assert counts["probes"] >= 0


async def test_stop_warm_pass_accepts_none() -> None:
    assert await stop_warm_pass(None) is False


def test_budget_constants_exist() -> None:
    assert warm_pass.WARM_PASS_BUDGET_SECONDS > 0
    assert warm_pass.TIER2_TIMEOUT_SECONDS > 0


def test_run_all_wires_the_recovery_cycle() -> None:
    """Source-inspection pin: run_all composes the #655 cycle, not a bare pass."""
    source = (
        Path(__file__).resolve().parent.parent / "src" / "corpus_kb" / "server_wiring.py"
    ).read_text(encoding="utf-8")
    assert (
        'warm_task = start_recovery(config, services["pool"] or services.get("gateway"))' in source
    )
    assert "stop_recovery(warm_task)" in source
