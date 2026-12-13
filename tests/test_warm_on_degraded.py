"""The degraded-serve warm trigger (degraded program W9a-3/4).

W9a-4 done-when: (a) fire on fast-fail, (b) fire on a dead-Ollama
answer, (c) a second query inside the interval does not re-fire, and
(d) the pass never raises into the request path. The trigger rides the
ONE warm mechanism (``warm_pass.start_warm_pass``) — no second one.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

import corpus_kb.warm_pass as warm_pass
from corpus_kb.handlers.query_vector_ollama_arm import _maybe_warm
from corpus_kb.warm_pass import WARM_DEGRADED_INTERVAL_SECONDS, warm_on_degraded


class _EmbedderDouble:
    """The minimal embedder double the arm helper reads."""

    def __init__(self, last_note: str | None = None) -> None:
        self.last_note = last_note


@pytest.fixture(autouse=True)
def _reset_fire_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """One process-wide timestamp; every test starts unfired."""
    monkeypatch.setattr(warm_pass, "_last_degraded_fire", None)


@pytest.fixture(autouse=True)
def _no_probe_arming(monkeypatch: pytest.MonkeyPatch) -> None:
    """Arming the #655 probe is pinned per test; the rest run without it."""
    monkeypatch.setattr("corpus_kb.degraded_probe.arm_probe", lambda: False)


async def test_warm_on_degraded_arms_the_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """A1: every degraded signal arms the idle self-heal probe, throttled or not."""
    arms = {"n": 0}

    def _counting_arm() -> bool:
        arms["n"] += 1
        return True

    monkeypatch.setattr("corpus_kb.degraded_probe.arm_probe", _counting_arm)
    fires: list[Any] = []
    _stub_start(monkeypatch, fires)
    assert warm_on_degraded() is True
    monkeypatch.setattr(warm_pass, "_last_degraded_fire", time.monotonic())
    assert warm_on_degraded() is False  # the warm pass is throttled inside the interval
    assert arms["n"] == 2, "the probe still arms on a throttled signal"


def _stub_start(monkeypatch: pytest.MonkeyPatch, fires: list[Any]) -> None:
    """Pin start_warm_pass; it records the config and returns a task double."""

    def fake_start(cfg: dict[str, Any]) -> object:
        fires.append(cfg)
        return object()  # any non-None object passes the task check

    monkeypatch.setattr(warm_pass, "start_warm_pass", fake_start)


async def test_fires_on_fast_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """(a) A deadline expiry fires the warm pass once."""
    fires: list[Any] = []
    _stub_start(monkeypatch, fires)

    fired = warm_on_degraded()

    assert fired is True
    assert len(fires) == 1
    assert "embedding" in fires[0]


async def test_fires_on_dead_ollama_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """(b) A dead-Ollama degraded answer fires the warm pass."""
    fires: list[Any] = []
    _stub_start(monkeypatch, fires)
    embedder = _EmbedderDouble(last_note="Ollama call failed at http://x; returning zero vectors.")

    _maybe_warm(embedder, None)

    assert len(fires) == 1


async def test_second_query_inside_interval_does_not_refire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(c) The once-per-interval guard stops a query storm from spawning a
    warm storm: calls inside WARM_DEGRADED_INTERVAL_SECONDS are no-ops."""
    fires: list[Any] = []
    _stub_start(monkeypatch, fires)

    first = warm_on_degraded()
    second = warm_on_degraded()
    third = _maybe_warm(_EmbedderDouble(last_note="degraded"), None)

    assert first is True
    assert second is False
    assert third is None  # the helper ran, the guard swallowed the fire
    assert len(fires) == 1


async def test_refires_after_the_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard releases after WARM_DEGRADED_INTERVAL_SECONDS: a shorter
    interval (pinned to 0) lets the next degraded serve fire again."""
    fires: list[Any] = []
    _stub_start(monkeypatch, fires)
    monkeypatch.setattr(warm_pass, "WARM_DEGRADED_INTERVAL_SECONDS", 0.0)

    assert warm_on_degraded() is True
    assert warm_on_degraded() is True
    assert len(fires) == 2


async def test_pass_never_raises_into_the_request_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(d) A broken warm seam or a broken config loader is a ``False``,
    never an exception escaping into the request."""

    def broken_start(cfg: dict[str, Any]) -> None:
        raise RuntimeError("pool exploded")

    monkeypatch.setattr(warm_pass, "start_warm_pass", broken_start)
    assert warm_on_degraded() is False

    monkeypatch.setattr(warm_pass, "start_warm_pass", lambda cfg: None)
    assert warm_on_degraded() is False

    import corpus_kb.config as config_module

    def broken_load(path: str | None = None) -> dict[str, Any]:
        raise RuntimeError("config exploded")

    monkeypatch.setattr(config_module, "load_config", broken_load)
    assert warm_on_degraded() is False


async def test_interval_constant_is_module_pinned() -> None:
    """No config leaf (K1): the interval is a module constant, 300 s."""
    assert WARM_DEGRADED_INTERVAL_SECONDS == 300.0
