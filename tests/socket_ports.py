"""Shared test helper: one free loopback TCP port (F3b residue, issue #674).

The shipped socket server derives its JSON-RPC port from ``--port + 1000``
(on Windows), so a test runner port must leave BOTH ports free. The two
F3b leg files carried byte-identical copies of this helper; the copies
now live here and the legs import it.
"""

from __future__ import annotations

import socket
import sys


def free_tcp_port() -> int:
    """One free loopback TCP port (the Windows +1000 guard included)."""
    while True:
        with socket.socket() as first:
            first.bind(("127.0.0.1", 0))
            port = int(first.getsockname()[1])
        if sys.platform != "win32":
            return port
        if port > 64535:
            continue
        try:
            with socket.socket() as second:
                second.bind(("127.0.0.1", port + 1000))
            return port
        except OSError:
            continue
