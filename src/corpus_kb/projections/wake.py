"""Write-wake primitive for the projection loops (moving-parts design F4).

One :class:`asyncio.Event` PER WAITER is set at the one seam every
event-producing write crosses: ``CorpusApplication.save``
(``domain/application.py``). The projection loops wait on their own
event with a timeout instead of a fixed 1-second poll: an in-process
write is projected within milliseconds, and a quiet server costs one
loop pass per idle period.

A write from OUTSIDE the process (a CLI ingest against a shared store)
cannot set an in-process event; the wait timeout covers it. The design
accepts that: after F3 every local write goes through the server, and a
foreign writer is seen within one idle period.

The per-waiter shape is the round-2 contract: every registered waiter
observes every notify, and one waiter's ``consume`` can never blind
another (a shared single Event let one loop's consume erase the signal
a second loop had not observed yet — up to one idle period of
staleness, worse than the 1-second poll it replaced).
"""

from __future__ import annotations

import asyncio

#: Idle wait in seconds. A loop that sees no wake re-checks the event
#: store after this many seconds. A module constant on purpose: a config
#: leaf costs a lockstep row, a matrix row, and docs (design F4).
IDLE_WAIT_SECONDS = 30.0


class WriteWake:
    """The seam's wake signal, fanned out to one event per waiter task.

    ``notify`` is called from the seam, on the server loop thread, after
    a successful event append; it sets EVERY registered event, so every
    waiter — parked or mid-pass — observes it. ``wait`` registers the
    calling task's own event on first use and never unregisters it; the
    slot persists across the loop's processing passes, so a write that
    lands mid-pass is seen by that loop's very next wait. ``consume``
    clears only the CALLING task's event: no waiter can erase another
    waiter's unobserved signal. The registry adds zero SQL; the idle
    budget is unchanged.
    """

    def __init__(self) -> None:
        self._slots: dict[asyncio.Task[None], asyncio.Event] = {}

    def _slot_for_current_task(self) -> asyncio.Event:
        """The calling task's own event, created on first use."""
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("WriteWake.wait runs inside a task.")
        slot = self._slots.get(task)
        if slot is None:
            slot = asyncio.Event()
            self._slots[task] = slot
        return slot

    def notify(self) -> None:
        """A write landed; release every registered waiter.

        Outside a running loop (a sync caller in a worker thread) there
        is nothing to wake; those writes ride the wait timeout. All
        waiters live on the server loop, and each slot is only ever set
        — a slot is never rebound to another loop or task, so a notify
        can never overwrite a signal a waiter has not observed.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        for slot in list(self._slots.values()):
            slot.set()

    async def wait(self, timeout: float | None = None) -> bool:
        """Wait on the calling task's own event or the idle timeout.

        True = woken by a write; False = the idle timeout elapsed. The
        timeout default reads the module constant at call time, so tests
        can shrink the idle period without touching the loops.
        """
        seconds = IDLE_WAIT_SECONDS if timeout is None else timeout
        slot = self._slot_for_current_task()
        try:
            await asyncio.wait_for(slot.wait(), seconds)
        except TimeoutError:
            return False
        return True

    def consume(self) -> None:
        """Clear the CALLING task's wake. Call only after a True ``wait``."""
        task = asyncio.current_task()
        if task is not None:
            slot = self._slots.get(task)
            if slot is not None:
                slot.clear()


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
