"""The model-lane keep-alive binding: request capture and honest drift.

The three Ollama lanes (embed, ping, rerank) must send the resolved
``keep_alive`` — and with no config and no measured binding, every
request body stays byte for byte what it shipped as. The capture uses a
real ollama client over an httpx mock transport, so the assertion runs
against the actual request body the daemon would receive.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from ollama import Client as RealOllamaClient

from corpus_kb._setup.probe import bindings, model_trial
from corpus_kb.rag import rerank_gate
from corpus_kb.rag.embedder import OllamaEmbedder
from corpus_kb.rag.keep_alive import resolve_keep_alive
from corpus_kb.rag.keep_alive_settings import (
    forget_bindings,
    keep_alive_from_config,
    resolve_model_runtime_binding,
)
from corpus_kb.rag.reranker import OllamaReranker
from corpus_kb.warm_pass import WarmPassReport, _run_tiers

_DIMENSIONS = 16


@pytest.fixture(autouse=True)
def _isolated_rerank_state() -> None:
    """Clean the module caches suite members before this file may poison.

    A test that scores against a server without the rerank model marks
    the pair missing in ``rerank_gate._MISSING``; the registry is
    module-global, so this file's reranker calls would then return
    before any generate. The probe binding cache gets the same wipe so
    a real ``~/.corpus-kb/probe`` row cannot leak into these asserts.
    """
    rerank_gate._MISSING.clear()
    forget_bindings()


def _probe_pair(directory: Path, family: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    machine = {"schema_version": 1, "fingerprint": {"id": "sha256:kap"}}
    payload = {
        "schema_version": 1,
        "fingerprint_id": "sha256:kap",
        "bindings": {"model_runtime": family},
    }
    (directory / "machine.json").write_text(json.dumps(machine), encoding="utf-8")
    (directory / "kernel_bindings.json").write_text(json.dumps(payload), encoding="utf-8")
    return directory


def _reader_case(
    monkeypatch: pytest.MonkeyPatch, directory: Path | None, family: dict[str, Any] | None
) -> Any:
    if directory is not None and family is not None:
        _probe_pair(directory, family)
    monkeypatch.setattr("corpus_kb.rag.keep_alive_settings.PROBE_DIR", directory)
    forget_bindings()
    return resolve_model_runtime_binding()


def test_reader_measured_value_and_cold_and_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = _reader_case(
        monkeypatch, tmp_path / "measured", {"chosen": "30m", "decided_by": "measured"}
    )
    assert got.keep_alive == "30m" and got.source == "recorded"
    got = _reader_case(monkeypatch, tmp_path / "cold", {"chosen": "cold", "decided_by": "measured"})
    assert got.keep_alive is None and got.source == "recorded"
    got = _reader_case(
        monkeypatch, tmp_path / "unmeasured", {"chosen": "30m", "decided_by": "default"}
    )
    assert got.keep_alive is None and got.source == "default"
    got = _reader_case(monkeypatch, tmp_path / "stale", None)
    assert got.keep_alive is None and got.source == "default"
    (tmp_path / "stale").mkdir(exist_ok=True)
    (tmp_path / "stale" / "kernel_bindings.json").write_text("broken", encoding="utf-8")
    got = _reader_case(monkeypatch, tmp_path / "stale", None)
    assert got.keep_alive is None and got.source == "default"


def test_rule_gates_measured_evidence() -> None:
    measured = {"hardware": {"ram_bytes": {"bytes": 32 * (1 << 30)}}}
    win = {
        "status": "measured",
        "re_ready_ms_p50": 11250.0,
        "re_ready_ms_band": "b8000_16000",
        "resident_bytes": 2_600_000_000,
        "horizon": "30m",
    }
    verdict = bindings._resolve_model_runtime(measured, win)
    assert verdict["chosen"] == "30m" and verdict["decided_by"] == "measured"
    fat = dict(win, resident_bytes=20 * (1 << 30))
    assert bindings._resolve_model_runtime(measured, fat)["chosen"] == "cold"
    fast = dict(win, re_ready_ms_band="b250_500")
    assert bindings._resolve_model_runtime(measured, fast)["chosen"] == "cold"
    noisy = dict(win)
    noisy.pop("re_ready_ms_band")
    assert bindings._resolve_model_runtime(measured, noisy)["decided_by"] == "insufficient"
    assert bindings._resolve_model_runtime(measured, {"status": "skipped"})["decided_by"] == (
        "default"
    )
    no_ram = {"hardware": {}}
    assert bindings._resolve_model_runtime(no_ram, win)["decided_by"] == "insufficient"


def test_trial_skips_honestly_without_a_model() -> None:
    assert model_trial.keep_alive_trial(None, None)["status"] == "skipped"
    assert "does not list" not in model_trial.keep_alive_trial("http://h", "")["reason"]


def test_trial_measures_and_leaves_the_lane_unloaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class _FakeClient:
        def list(self) -> SimpleNamespace:
            return SimpleNamespace(models=[SimpleNamespace(model="m")])

        def ps(self) -> SimpleNamespace:
            return SimpleNamespace(models=[SimpleNamespace(model="m", size=2_600_000_000)])

        def embed(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return {}

    fake_ollama = SimpleNamespace(Client=lambda host, timeout: _FakeClient())
    monkeypatch.setitem(sys.modules, "ollama", fake_ollama)
    row = model_trial.keep_alive_trial("http://h", "m", reps=2)
    assert row["status"] == "measured"
    assert row["resident_bytes"] == 2_600_000_000
    assert isinstance(row["re_ready_ms_p50"], float)
    assert calls[-1]["keep_alive"] == "0", "the trial must leave the lane unloaded"
    assert calls[0]["keep_alive"] == "1m", "the size read holds the lane briefly"


def test_config_override_and_blank_leaf() -> None:
    assert keep_alive_from_config({"model_runtime": {"keep_alive": "5m"}}) == "5m"
    assert keep_alive_from_config({"model_runtime": {"keep_alive": "  "}}) is None
    assert keep_alive_from_config({"model_runtime": {"keep_alive": None}}) is None
    assert keep_alive_from_config({}) is None
    assert keep_alive_from_config(None) is None
    assert resolve_keep_alive({"model_runtime": {"keep_alive": "5m"}}, "10m") == "5m"


def _embed_payloads(monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]) -> list[dict]:
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "embeddings": [[0.5] * _DIMENSIONS for _ in payloads[-1]["input"]],
                "prompt_eval_count": 1,
            },
        )

    def fake_client(**kwargs: Any) -> RealOllamaClient:
        return RealOllamaClient(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("ollama.Client", fake_client)
    embedder = OllamaEmbedder(config)
    embedder.embed_batch(["a"])
    embedder.embed("b")
    return payloads


def test_embed_lane_default_byte_identical_and_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = {"embedding": {"base_url": "http://127.0.0.1:9", "dimensions": _DIMENSIONS}}
    payloads = _embed_payloads(monkeypatch, config)
    assert len(payloads) == 2
    for payload in payloads:
        assert payload["keep_alive"] == "10m"
    payloads = _embed_payloads(
        monkeypatch,
        {"embedding": {"dimensions": _DIMENSIONS}, "model_runtime": {"keep_alive": "5m"}},
    )
    for payload in payloads:
        assert payload["keep_alive"] == "5m"


def test_embed_lane_follows_the_measured_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _probe_pair(tmp_path, {"chosen": "45m", "decided_by": "measured"})
    monkeypatch.setattr("corpus_kb.rag.keep_alive_settings.PROBE_DIR", tmp_path)
    forget_bindings()
    payloads = _embed_payloads(monkeypatch, {"embedding": {"dimensions": _DIMENSIONS}})
    assert all(payload["keep_alive"] == "45m" for payload in payloads)


def _reranker_generate_kwargs(monkeypatch: pytest.MonkeyPatch, config: Any) -> list[dict]:
    calls: list[dict] = []

    def fake_generate(**kwargs: Any) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(response="the answer is no")

    reranker = OllamaReranker(config)
    monkeypatch.setattr(reranker, "_client", SimpleNamespace(generate=fake_generate))
    reranker.score("query", ["chunk text"])
    return calls


def test_rerank_omits_by_default_and_sends_when_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _reranker_generate_kwargs(monkeypatch, {"reranking": {"enabled": True}})
    assert calls and all(kwargs.get("keep_alive") is None for kwargs in calls)
    config = {"reranking": {"enabled": True}, "model_runtime": {"keep_alive": "15m"}}
    calls = _reranker_generate_kwargs(monkeypatch, config)
    assert all(kwargs.get("keep_alive") == "15m" for kwargs in calls)


def test_ping_omits_by_default_and_sends_when_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    embed_calls: list[dict] = []

    class _FakeClient:
        def list(self) -> SimpleNamespace:
            return SimpleNamespace(models=[SimpleNamespace(model="m")])

        def embed(self, **kwargs: Any) -> dict[str, Any]:
            embed_calls.append(kwargs)
            return {}

    monkeypatch.setattr("corpus_kb.warm_pass._new_client", lambda base_url: _FakeClient())
    report = WarmPassReport()
    asyncio.run(_run_tiers({"embedding": {"base_url": "http://h", "model": "m"}}, report))
    assert embed_calls and embed_calls[-1].get("keep_alive") is None
    _probe_pair(tmp_path, {"chosen": "30m", "decided_by": "measured"})
    monkeypatch.setattr("corpus_kb.rag.keep_alive_settings.PROBE_DIR", tmp_path)
    forget_bindings()
    asyncio.run(_run_tiers({"embedding": {"base_url": "http://h", "model": "m"}}, report))
    assert embed_calls[-1].get("keep_alive") == "30m"
