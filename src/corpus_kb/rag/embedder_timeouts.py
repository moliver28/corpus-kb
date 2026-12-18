"""The embed lanes' timeout profiles and their two clients.

Split out of ``rag/embedder.py`` (latency pass Wave 1: the two-lane
kill set grew the embedder past its recorded size ceiling; the lane
profile is one cohesive seam, so it moves whole). The heavy imports
(httpx, the ollama client) stay INSIDE the builder, keeping the Wave 0c
lazy-boot contract: only a real embedder build pays them.

Two lanes, one embedder (kills (a) and (c)):

- The INGEST lane keeps the issue #468 all-four 120 s timeout: an ingest
  that starts while the daemon is still coming up waits for it.
- The QUERY lane binds connect at QUERY_CONNECT_TIMEOUT_SECONDS (owner
  approval on record, 2026-12-16, reply "c"): a nothing-listening host
  degrades a query in a quarter second instead of this OS's ~2.03 s
  closed-port refuse wall. A live cold load is the READ phase and keeps
  the 120 s read bound on both lanes.

Every call on both lanes sends ``keep_alive=EMBED_KEEP_ALIVE`` so
Ollama's default 5-minute idle unload stops re-charging the cold load
(issue #541 pattern; the same value rag/contextualizer.py uses).
"""

from __future__ import annotations

from typing import Any

# Bound on every embed call (seconds). Same contract as nli_client.py
# (commit 3e37bed): without a client timeout, a server that accepts TCP
# but never answers blocks the caller forever. 120s covers a cold model
# load on CPU; slower than that must DEGRADE (zero vectors).
EMBED_TIMEOUT_SECONDS = 120.0

# QUERY-side embed wall clock (W9a-1): a query never waits on a wedged
# backend for the ingest budget; rag/query_embed.py applies it.
QUERY_EMBED_DEADLINE_SECONDS = 5.0

# Kill (a) latency pass Wave 1: keep_alive on EVERY embed call.
EMBED_KEEP_ALIVE = "10m"

# Kill (c) latency pass Wave 1 — owner-approved 2026-12-16 (reply "c"):
# the QUERY-path connect timeout.
QUERY_CONNECT_TIMEOUT_SECONDS = 0.25


def build_lane_clients(
    host: str,
    ingest_timeout: float = EMBED_TIMEOUT_SECONDS,
    query_connect_timeout: float = QUERY_CONNECT_TIMEOUT_SECONDS,
) -> tuple[Any, Any]:
    """Build (ingest_client, query_client) for one embedder host.

    The profiles differ in the CONNECT phase only; read/write/pool stay
    at the ingest budget on both lanes. The bounds arrive as parameters
    so tests can patch the embedder module's constants (the committed
    monkeypatch seam) and the builder honors the patched values.
    """
    import httpx
    from ollama import Client

    ingest = Client(
        host=host,
        timeout=httpx.Timeout(
            connect=ingest_timeout,
            read=ingest_timeout,
            write=ingest_timeout,
            pool=ingest_timeout,
        ),
    )
    query = Client(
        host=host,
        timeout=httpx.Timeout(
            connect=query_connect_timeout,
            read=ingest_timeout,
            write=ingest_timeout,
            pool=ingest_timeout,
        ),
    )
    return ingest, query
