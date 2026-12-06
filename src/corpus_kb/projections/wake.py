"""Write-wake primitive for the projection loops (moving-parts design F4).

One :class:`asyncio.Event` is set at the one seam every event-producing
write crosses: ``CorpusApplication.save`` (``domain/application.py``).
The projection loops wait on that event with a timeout instead of a
fixed 1-second poll: an in-process write is projected within
milliseconds, and a quiet server costs one loop pass per idle period.

A write from OUTSIDE the process (a CLI ingest against a shared store)
cannot set an in-process event; the wait timeout covers it. The design
accepts that: after F3 every local write goes through the server, and a
foreign writer is seen within one idle period.
"""

from __future__ import annotations

import asyncio

#: Idle wait in seconds. A loop that sees no wake re-checks the event
#: store after this many seconds. A module constant on purpose: a config
#: leaf costs a lockstep row, a matrix row, and docs (design F4).
IDLE_WAIT_SECONDS = 30.0


class WriteWake:
    """One wake signal shared by every writer and every projection loop.

    ``notify`` is called from the seam, on the server loop thread, after
    a successful event append. ``wait`` returns True only when a write
    set the signal; the caller consumes (clears) the signal right after a
    True wait, BEFORE it processes — so a write that lands during
    processing re-sets the signal and the next wait returns at once.
    That ordering is what bounds N writes to at most N+1 loop passes and
    leaves no lost-wake window between a timeout and the next wait.
    """

    def __init__(self) -> None:
        self._event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _event_for_current_loop(self) -> asyncio.Event:
        """The event bound to the running loop; rebind on a new loop."""
        loop = asyncio.get_running_loop()
        if self._event is None or self._loop is not loop:
            self._event = asyncio.Event()
            self._loop = loop
        return self._event

    def notify(self) -> None:
        """A write landed; release every waiter on this loop.

        Outside a running loop (a sync caller in a worker thread) there
        is nothing to wake; those writes ride the wait timeout.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._event_for_current_loop().set()

    async def wait(self, timeout: float | None = None) -> bool:
        """Wait for a write wake or the idle timeout.

        True = woken by a write; False = the idle timeout elapsed. The
        timeout default reads the module constant at call time, so tests
        can shrink the idle period without touching the loops.
        """
        seconds = IDLE_WAIT_SECONDS if timeout is None else timeout
        event = self._event_for_current_loop()
        try:
            await asyncio.wait_for(event.wait(), seconds)
        except TimeoutError:
            return False
        return True

    def consume(self) -> None:
        """Clear one wake. Call only right after ``wait`` returned True."""
        if self._event is not None:
            self._event.clear()


_WAKE = WriteWake()


def get_write_wake() -> WriteWake:
    """The process-wide wake the seam sets and the loops wait on."""
    return _WAKE


def notify_write() -> None:
    """The event-append seam calls this once per successful save."""
    _WAKE.notify()


def reset_write_wake() -> None:
    """Drop the process-wide wake (testing)."""
    global _WAKE
    _WAKE = WriteWake()


__all__ = [
    "IDLE_WAIT_SECONDS",
    "WriteWake",
    "get_write_wake",
    "notify_write",
    "reset_write_wake",
]
