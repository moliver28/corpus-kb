"""The rerank gate: process-lifetime skip after one "not found" answer.

After one 404-style failure for a (base_url, model) pair, every later
score() call returns None without an HTTP attempt, so an enabled stage
with a missing model costs one failure, not one per search.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from ollama import ResponseError

from corpus_kb.rag import rerank_gate
from corpus_kb.rag.reranker import OllamaReranker


@pytest.fixture(autouse=True)
def _gate_reset() -> Iterator[None]:
    rerank_gate._MISSING.clear()
    yield
    rerank_gate._MISSING.clear()


def test_gate_marks_and_skips() -> None:
    rerank_gate.mark_missing("http://127.0.0.1:11434", "m")
    assert rerank_gate.is_known_missing("http://127.0.0.1:11434", "m") is True
    assert rerank_gate.is_known_missing("http://127.0.0.1:11434", "other") is False


def test_score_skips_after_first_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    reranker = OllamaReranker({"reranking": {"enabled": True, "model": "qwen3-reranker:4b"}})
    calls: list[str] = []

    def fake_generate(self: object, prompt: str) -> dict:
        calls.append(prompt)
        raise ResponseError("model 'qwen3-reranker:4b' not found, try pulling it first")

    monkeypatch.setattr(OllamaReranker, "_generate", fake_generate)
    first = reranker.score("q", ["a", "b"])
    assert first is None
    assert len(calls) == 1
    assert rerank_gate.is_known_missing(reranker.base_url, reranker.model)

    second = reranker.score("q", ["a", "b"])
    assert second is None
    assert len(calls) == 1  # gate short-circuit: no second HTTP attempt
