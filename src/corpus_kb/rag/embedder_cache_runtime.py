"""The event-loop home for the persistent embedding cache (issue #539).

asyncpg connections bind to the loop that created them. The cache runs
inside worker threads (``embed_batch`` reaches the cache through
``asyncio.to_thread``), so a fresh ``asyncio.run`` per call would touch the
caller's shared pool from a different loop and corrupt its connections.
One daemon loop thread owns every cache call instead:

- Coroutines ride ``run_coroutine_threadsafe`` onto that loop.
- A Postgres cache gets its own small pool, created ON the cache loop, so
  the caller's shared pool is never crossed with a foreign loop.
- A DuckDB gateway keeps its passed-in object: its one connection is
  thread-locked by design.

The thread is a daemon and lives for the process: the cache is best
effort and shuts down with the process. Every call carries a wall-clock
bound, so a wedged store degrades to a miss instead of hanging ingest
(the nli_client lesson).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Coroutine
from typing import Any

from corpus_kb.errors import DatabaseUnavailableError
from corpus_kb.storage.gateway import PostgresGateway, SqlGateway

logger = logging.getLogger(__name__)

#: Wall-clock bound per cache call (seconds). A store slower than this
#: counts as a miss; the caller keeps embedding without the cache.
CACHE_CALL_TIMEOUT_SECONDS = 120.0

#: Dedicated pool shape for the Postgres cache arm: tiny, lazy, and used
#: only by this module. The shared pool keeps serving the handlers.
_CACHE_POOL_MIN = 0
_CACHE_POOL_MAX = 2

#: The breaker opens after this many straight cache-call failures and
#: stops touching the store (issue #551). Fixed constants (K1: no
#: config leaf).
BREAKER_FAILURE_THRESHOLD = 3

#: Seconds an open breaker waits before one half-open probe call may
#: try the store again. A probe win closes it; a probe loss re-opens it.
BREAKER_COOLDOWN_SECONDS = 60.0

_LOOP: asyncio.AbstractEventLoop | None = None
_LOOP_LOCK = threading.Lock()


def cache_loop() -> asyncio.AbstractEventLoop:
    """Return the one long-lived loop that runs every cache coroutine."""
    global _LOOP
    with _LOOP_LOCK:
        if _LOOP is None or _LOOP.is_closed():
            _LOOP = asyncio.new_event_loop()
            threading.Thread(target=_LOOP.run_forever, name="embedding-cache", daemon=True).start()
        return _LOOP


class _Breaker:
    """A small breaker for the cache store (issue #551).

    Straight cache failures open it: it then refuses calls without
    touching the store. After the cooldown one half-open probe call
    decides: a probe win closes the breaker, a probe loss re-opens it.
    One success resets the failure count. Calls arrive from worker
    threads, so the state sits behind a lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None
        self._probe = False

    def allow(self) -> bool:
        """True when a call may run; False refuses the call outright."""
        with self._lock:
            self._probe = False
            if self._opened_at is None:
                return True
            if time.monotonic() - self._opened_at >= BREAKER_COOLDOWN_SECONDS:
                self._probe = True  # one call decides; a loss re-opens
                return True
            return False

    def record_success(self) -> None:
        """Close the breaker and clear the count."""
        with self._lock:
            self._failures = 0
            self._opened_at = None
            self._probe = False

    def record_failure(self) -> None:
        """Count the failure; a threshold run (or a lost probe) opens it."""
        with self._lock:
            self._failures += 1
            if self._probe or self._failures >= BREAKER_FAILURE_THRESHOLD:
                self._opened_at = time.monotonic()
                self._failures = 0
            self._probe = False


class CacheRuntime:
    """Run one cache coroutine on the cache loop with an honest bound.

    ``gateway`` is the caller-provided seam. When it wraps a shared
    asyncpg pool (``PostgresGateway``), this runtime builds its own pool
    from the configured DSN so the shared pool is never touched from the
    cache loop. Any other gateway (DuckDB driver, test double) runs as
    given: the DuckDB driver is thread-locked, and test doubles carry no
    live connections.
    """

    def __init__(self, gateway: SqlGateway) -> None:
        self._gateway = gateway
        self._needs_own_pool = isinstance(gateway, PostgresGateway)
        self._own: SqlGateway | None = None
        self._own_lock = threading.Lock()
        self._own_error: str | None = None
        self._breaker = _Breaker()

    def run(self, make_coro: Callable[[SqlGateway], Coroutine[Any, Any, Any]]) -> Any:
        """Run one cache coroutine to completion; raise on any failure.

        The coroutine receives the prepared gateway, so a Postgres cache
        never touches the caller's shared pool. The coroutine object is
        built only after the pool is ready, so a skipped or failed
        preparation never leaks an un-awaited coroutine.

        A call that outlives its bound is CANCELLED on the cache loop,
        not left to burn the bound again (issue #551). Straight cache
        failures arm a small breaker: after the threshold it refuses
        calls without touching the store, one probe call after the
        cooldown decides, and a refused call raises the typed
        ``DatabaseUnavailableError``. The caller's degrade-to-miss
        handling is unchanged.
        """
        if not self._breaker.allow():
            raise DatabaseUnavailableError(
                "The embedding cache store keeps failing.",
                remediation=(
                    "Nothing to do. The cache is skipped, embeddings still compute, "
                    "and the cache tries the store again soon."
                ),
            )
        loop = cache_loop()
        try:
            gateway = self._ready_gateway(loop)
        except Exception:
            self._breaker.record_failure()
            raise
        future = asyncio.run_coroutine_threadsafe(make_coro(gateway), loop)
        try:
            result = future.result(CACHE_CALL_TIMEOUT_SECONDS)
        except TimeoutError:
            future.cancel()  # stop the wedged call on the cache loop
            self._breaker.record_failure()
            raise
        except BaseException:
            self._breaker.record_failure()
            raise
        self._breaker.record_success()
        return result

    def _ready_gateway(self, loop: asyncio.AbstractEventLoop) -> SqlGateway:
        """Return the gateway this call must use, prepared for the loop."""
        if not self._needs_own_pool:
            return self._gateway
        with self._own_lock:
            if self._own is not None or self._own_error is not None:
                if self._own is None:
                    raise RuntimeError(self._own_error or "cache pool unavailable")
                return self._own
            try:
                self._own = asyncio.run_coroutine_threadsafe(
                    self._build_own_gateway(), loop
                ).result(CACHE_CALL_TIMEOUT_SECONDS)
            except Exception as exc:  # best effort: no pool, no cache
                self._own_error = str(exc)
                logger.warning(
                    "embedding_cache_2560 disabled: its own pool failed to open: %s", exc
                )
                raise RuntimeError(str(exc)) from exc
            return self._own

    async def _build_own_gateway(self) -> SqlGateway:
        """Open the dedicated pool on the cache loop and wrap it.

        The DSN comes from the config the rest of the process uses, so
        the cache lands in the same database the handlers serve.
        """
        pool = await _create_pool(
            dsn=_cache_dsn(),
            min_size=_CACHE_POOL_MIN,
            max_size=_CACHE_POOL_MAX,
            command_timeout=CACHE_CALL_TIMEOUT_SECONDS,
        )
        return PostgresGateway(pool)


async def _create_pool(dsn: str, min_size: int, max_size: int, command_timeout: float) -> Any:
    """Open one asyncpg pool (module-level for test substitution)."""
    import asyncpg

    return await asyncpg.create_pool(
        dsn, min_size=min_size, max_size=max_size, command_timeout=command_timeout
    )


def _cache_dsn() -> str:
    """The effective database DSN (module-level for test substitution)."""
    from corpus_kb.config import load_config
    from corpus_kb.storage.connect import config_conn_str

    return config_conn_str(load_config())
