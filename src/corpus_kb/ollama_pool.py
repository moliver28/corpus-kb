"""One ``ollama.Client`` per base URL per process (moving-parts design F5a).

Every call site used to build a fresh ``Client`` per call. Each build
costs about 11 ms of httpx setup and drops the previous connection pool,
so a coding run paid setup on every generate. The pool hands out one
client per base URL: N calls reuse one client and its keep-alive
connections.

Timeout contract: the first caller's timeout binds for that base URL for
the whole process. Every current caller passes 120 seconds, so this is
behavior-preserving today; a caller that needs a longer timeout must
raise it everywhere or build its own client.
"""

from __future__ import annotations

import threading
from typing import Any

__all__ = ["client_for", "reset_clients"]


_lock = threading.Lock()
_clients: dict[str, Any] = {}


def client_for(base_url: str, timeout: float = 120.0) -> Any:
    """Return the process-wide ``ollama.Client`` for ``base_url``.

    The first call builds; every later call returns the same object.
    The ``ollama`` import stays inside: module import costs nothing for
    CLI commands that never reach a model call.
    """
    client = _clients.get(base_url)
    if client is not None:
        return client
    with _lock:
        client = _clients.get(base_url)
        if client is None:
            from ollama import Client

            client = Client(host=base_url, timeout=timeout)
            _clients[base_url] = client
        return client


def reset_clients() -> None:
    """Drop every pooled client (testing only)."""
    global _clients
    with _lock:
        _clients = {}
