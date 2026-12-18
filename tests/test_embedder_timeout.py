"""Embed read-timeout contract tests (issue #468).

Two bounds hold on the Ollama embed call path:

1. A stalled server (accepts TCP, never answers) must return zero vectors
   inside the timeout budget, and the wall-clock deadline must stop new
   sub-batches once the budget is spent. The httpx read timeout alone is
   not enough: it is a per-chunk inactivity bound, so a server that drips
   keep-alive bytes can starve it and block a worker for many minutes.
2. An oversized ``input`` batch must split into sub-batches no larger than
   the batch cap (module constant ``EMBED_MAX_BATCH_TEXTS``, default of the
   ``embedding.max_batch_texts`` config key).

No live Ollama: test 1 uses a local threaded TCP stub, test 2 an
``httpx.MockTransport`` transport injected through the ollama client.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any

import httpx
import pytest
from ollama import Client as RealOllamaClient

from corpus_kb.errors import EmbedderUnavailable
from corpus_kb.rag import embedder as embedder_module
from corpus_kb.rag.embedder import OllamaEmbedder
from corpus_kb.rag.query_embed import embed_query_with_deadline
from corpus_kb.socket_frames import typed_error_frame

pytestmark = [pytest.mark.ollama]

_STUB_TIMEOUT = 1.0
_DIMENSIONS = 8


def _config(base_url: str, **extra: Any) -> dict[str, Any]:
    embedding: dict[str, Any] = {
        "provider": "ollama",
        "model": "test-model",
        "base_url": base_url,
        "batch_size": 2,
        "dimensions": _DIMENSIONS,
        **extra,
    }
    return {"embedding": embedding}


class _StalledServer:
    """TCP stub that accepts requests and never sends a response byte.

    Each accepted connection is counted, drained (one recv consumes the
    request so the client's write succeeds), and then held open in silence.
    The hold releases when the server stops or after 30 seconds, whichever
    comes first.
    """

    def __init__(self) -> None:
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._listener.settimeout(0.5)
        host, port = self._listener.getsockname()[:2]
        self.base_url = f"http://{host}:{port}"
        self.requests = 0
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stopping.is_set():
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            self.requests += 1
            threading.Thread(target=self._hold, args=(conn,), daemon=True).start()

    def _hold(self, conn: socket.socket) -> None:
        try:
            conn.recv(65536)
            self._stopping.wait(30.0)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self) -> None:
        self._stopping.set()
        self._thread.join(timeout=2.0)
        self._listener.close()


def _mock_client(seen: list[int], dimensions: int) -> Any:
    """Build an ollama Client factory backed by httpx.MockTransport.

    The handler records the ``input`` length of every request and answers
    with that many vectors of ``dimensions`` width, so the embedder's
    returned-width validation passes.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        seen.append(len(payload["input"]))
        return httpx.Response(
            200,
            json={
                "embeddings": [[0.5] * dimensions for _ in payload["input"]],
                "prompt_eval_count": 3,
            },
        )

    def factory(**kwargs: Any) -> RealOllamaClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return RealOllamaClient(**kwargs)

    return factory


class TestStalledReadDegrades:
    def test_stalled_read_returns_zero_vectors_within_deadline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A silent server degrades inside the budget and the deadline stops
        new sub-batches: zero vectors, a recorded note, one API request.

        W9a-1 flip: this stays the INGEST contract (the 120 s budget; zero
        vectors + note). The query path pins its own deadline below.
        """
        server = _StalledServer()
        try:
            monkeypatch.setattr(embedder_module, "EMBED_TIMEOUT_SECONDS", _STUB_TIMEOUT)
            embedder = OllamaEmbedder(_config(server.base_url))
            started = time.monotonic()
            vectors = embedder.embed_batch(["a", "b", "c", "d"])
            elapsed = time.monotonic() - started
        finally:
            server.close()

        assert elapsed < _STUB_TIMEOUT + 5.0
        assert vectors == [[0.0] * _DIMENSIONS for _ in range(4)]
        assert embedder.last_note is not None
        assert server.requests == 1

    async def test_stalled_query_embed_fast_fails_at_query_deadline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """W9a-1: the query path fast-fails at QUERY_EMBED_DEADLINE_SECONDS.

        The ingest budget stays at its real 120 s value here, so the fast
        fail can only come from the query deadline. The caller serves the
        lexical arm and records the note instead of hanging for 120 s.
        """
        server = _StalledServer()
        try:
            monkeypatch.setattr(embedder_module, "QUERY_EMBED_DEADLINE_SECONDS", _STUB_TIMEOUT)
            embedder = OllamaEmbedder(_config(server.base_url))
            assert embedder_module.EMBED_TIMEOUT_SECONDS == 120.0
            started = time.monotonic()
            vectors, note = await embed_query_with_deadline(
                lambda: embedder.embed("the stalled query")
            )
            elapsed = time.monotonic() - started
        finally:
            server.close()

        assert vectors is None
        assert note is not None and "deadline" in note
        assert elapsed < _STUB_TIMEOUT + 5.0, "the query must not hit the 120 s budget"


class TestEmbedderUnavailableContract:
    """W9a-2: the 503 house class and its socket-query marshal."""

    def test_class_carries_the_law4_triple(self) -> None:
        error = EmbedderUnavailable("the embedder cannot answer")
        assert error.http_status == 503
        assert error.socket_code == -32007
        assert error.cli_exit == 3
        assert str(error) == "the embedder cannot answer"

    def test_socket_query_path_marshals_the_typed_frame(self) -> None:
        error = EmbedderUnavailable("the embedder cannot answer")
        frame = typed_error_frame(error, req_id=7)
        assert frame["id"] == 7
        assert frame["error"]["code"] == -32007
        assert frame["error"]["type"] == "embedder_unavailable"
        assert frame["error"]["remediation"] == error.remediation


class TestOversizedBatchSplits:
    def test_oversized_batch_splits_into_bounded_sub_batches(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 70-text input under an oversized ``batch_size`` goes out as
        capped sub-batches; the ``max_batch_texts`` config override lowers
        the cap."""
        cap = embedder_module.EMBED_MAX_BATCH_TEXTS

        seen_default: list[int] = []
        # The lazy client import (Wave 0c) reads the source module at call time.
        monkeypatch.setattr("ollama.Client", _mock_client(seen_default, _DIMENSIONS))
        embedder = OllamaEmbedder(_config("http://localhost:11434", batch_size=64))
        vectors = embedder.embed_batch([f"text-{i}" for i in range(70)])

        assert seen_default == [cap, cap, 70 - 2 * cap]
        assert all(size <= cap for size in seen_default)
        assert len(vectors) == 70
        assert all(len(vector) == _DIMENSIONS for vector in vectors)

        seen_override: list[int] = []
        monkeypatch.setattr("ollama.Client", _mock_client(seen_override, _DIMENSIONS))
        overridden = OllamaEmbedder(
            _config("http://localhost:11434", batch_size=64, max_batch_texts=8)
        )
        overridden.embed_batch([f"text-{i}" for i in range(20)])

        assert seen_override == [8, 8, 4]


class TestTwoLaneTimeouts:
    """Latency pass Wave 1 kills (a)+(c): two clients, one embedder.

    The INGEST lane keeps the issue #468 all-four 120 s timeout; the QUERY
    lane binds connect at QUERY_CONNECT_TIMEOUT_SECONDS (owner-approved
    2026-12-16, reply "c") so a nothing-listening host degrades a query in
    a quarter second instead of the OS's ~2.03 s refuse wall. Both lanes
    send keep_alive=EMBED_KEEP_ALIVE so Ollama's 5-minute idle unload
    stops re-charging the cold load.
    """

    def test_query_lane_pins_connect_and_ingest_lane_stays_at_120s(self) -> None:
        embedder = OllamaEmbedder(_config("http://127.0.0.1:9"))
        query_timeout = embedder._query_client._client.timeout
        ingest_timeout = embedder._client._client.timeout
        assert query_timeout.connect == embedder_module.QUERY_CONNECT_TIMEOUT_SECONDS
        assert embedder_module.QUERY_CONNECT_TIMEOUT_SECONDS == 0.25
        assert query_timeout.read == embedder_module.EMBED_TIMEOUT_SECONDS
        assert query_timeout.write == embedder_module.EMBED_TIMEOUT_SECONDS
        assert query_timeout.pool == embedder_module.EMBED_TIMEOUT_SECONDS
        values = (
            ingest_timeout.connect,
            ingest_timeout.read,
            ingest_timeout.write,
            ingest_timeout.pool,
        )
        for value in values:
            assert value == embedder_module.EMBED_TIMEOUT_SECONDS

    def test_both_lanes_send_keep_alive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            calls.append(payload)
            return httpx.Response(
                200,
                json={
                    "embeddings": [[0.5] * _DIMENSIONS for _ in payload["input"]],
                    "prompt_eval_count": 1,
                },
            )

        def fake_client(**kwargs: Any) -> RealOllamaClient:
            return RealOllamaClient(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr("ollama.Client", fake_client)
        embedder = OllamaEmbedder(_config("http://127.0.0.1:11434"))
        embedder.embed_batch(["ingest-a"])
        embedder.embed("query-b")
        assert len(calls) == 2
        for payload in calls:
            assert payload["keep_alive"] == embedder_module.EMBED_KEEP_ALIVE
            assert embedder_module.EMBED_KEEP_ALIVE == "10m"
