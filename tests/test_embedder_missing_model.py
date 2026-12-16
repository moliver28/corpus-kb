"""Missing-model degrade contract (design F5h).

Ollama answers ``model not found`` with an HTTP 404, and the ollama client
raises ``ollama.ResponseError`` for it. That error must degrade exactly
like a refused connection: zero vectors, the document marked degraded,
and a note that names the one command that fixes it
(``corpus-kb models pull``) plus the retry path (``corpus-kb ingest
--reembed``). No live Ollama: an ``httpx.MockTransport`` client answers
404 for every embed call.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from ollama import Client as RealOllamaClient

from corpus_kb.rag.embedder import OllamaEmbedder

_DIMENSIONS = 8
_MODEL = "test-model"


def _config() -> dict[str, Any]:
    return {
        "embedding": {
            "provider": "ollama",
            "model": _MODEL,
            "base_url": "http://localhost:11434",
            "dimensions": _DIMENSIONS,
        }
    }


def _missing_model_client() -> Any:
    """Client factory whose embed endpoint answers 404, Ollama's shape."""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        del payload  # the model is missing; the request body is irrelevant
        return httpx.Response(404, json={"error": f"model '{_MODEL}' not found"})

    def factory(**kwargs: Any) -> RealOllamaClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return RealOllamaClient(**kwargs)

    return factory


def test_missing_model_degrades_with_remedy_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 404 model-not-found degrades: zero vectors and the remedy note."""
    # The lazy client import (Wave 0c) reads the source module at call time.
    monkeypatch.setattr("ollama.Client", _missing_model_client())
    embedder = OllamaEmbedder(_config())
    vectors = embedder.embed_batch(["a", "b"])

    assert vectors == [[0.0] * _DIMENSIONS, [0.0] * _DIMENSIONS]
    assert embedder.last_note is not None
    assert "corpus-kb models pull" in embedder.last_note, embedder.last_note
    assert "--reembed" in embedder.last_note, embedder.last_note
    assert _MODEL in embedder.last_note, embedder.last_note
