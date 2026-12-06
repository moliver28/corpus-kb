"""Design F5(a): one ``ollama.Client`` per base URL per process.

Call-count contract: N calls return the same client object for one base
URL; a second base URL builds exactly one more client. The three coding
call sites (coder, NLI, resample) route through the pool, so their N
calls build exactly one client per base URL too.
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from corpus_kb.coding.coder_client import call_ollama
from corpus_kb.coding.uncertainty.nli_client import nli_mutual_entailment
from corpus_kb.coding.uncertainty.resample_client import resample_rationales
from corpus_kb.ollama_pool import client_for, reset_clients


class _FakeClient:
    """The construction counter: one instance per real Client build."""

    built: ClassVar[list[_FakeClient]] = []

    def __init__(self, host: str | None = None, **kwargs: Any) -> None:
        _FakeClient.built.append(self)
        self.host = host
        self.kwargs = kwargs

    def generate(self, **kwargs: Any) -> dict[str, Any]:
        return {"response": "", "logprobs": []}


@pytest.fixture()
def client_counter(monkeypatch: pytest.MonkeyPatch) -> list[_FakeClient]:
    reset_clients()
    _FakeClient.built = []
    monkeypatch.setattr("ollama.Client", _FakeClient)
    return _FakeClient.built


def test_n_calls_build_exactly_one_client_per_base_url(
    client_counter: list[_FakeClient],
) -> None:
    for _ in range(5):
        first = client_for("http://localhost:11434", 120.0)
        again = client_for("http://localhost:11434", 120.0)
        assert first is again
    assert len(client_counter) == 1


def test_second_base_url_builds_exactly_one_more_client(
    client_counter: list[_FakeClient],
) -> None:
    for _ in range(3):
        a = client_for("http://localhost:11434", 120.0)
        b = client_for("http://localhost:9999", 60.0)
        assert a is not b
    assert len(client_counter) == 2


def test_construction_holds_host_and_timeout(
    client_counter: list[_FakeClient],
) -> None:
    client = client_for("http://localhost:1234", 60.0)
    assert client.host == "http://localhost:1234"
    assert client.kwargs["timeout"] == 60.0


async def test_coder_client_n_calls_build_one_client(
    client_counter: list[_FakeClient],
) -> None:
    for _ in range(3):
        result = await call_ollama("window", "m", "http://localhost:11434")
        assert isinstance(result, dict) and "error" in result
    assert len(client_counter) == 1


async def test_nli_client_n_calls_build_one_client(
    client_counter: list[_FakeClient],
) -> None:
    for _ in range(3):
        assert await nli_mutual_entailment("a", "b", base_url="http://localhost:11434") is None
    assert len(client_counter) == 1


async def test_resample_client_n_calls_build_one_client(
    client_counter: list[_FakeClient],
) -> None:
    out = await resample_rationales("text", "code", "def", 3, "m", "http://localhost:11434")
    assert out == []  # the canned reply is empty; empty samples are dropped
    assert len(client_counter) == 1


def test_reset_clients_drops_every_client(client_counter: list[_FakeClient]) -> None:
    client_for("http://localhost:11434", 120.0)
    assert len(client_counter) == 1
    reset_clients()
    client_for("http://localhost:11434", 120.0)
    assert len(client_counter) == 2
