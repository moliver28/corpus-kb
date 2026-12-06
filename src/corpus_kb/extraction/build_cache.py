"""One extractor build per configuration per process (design F5b).

``create_extractor`` used to build a fresh extractor per call, so a
GLiNER2 deployment reloaded the weights for every ingest document. The
build cache constructs on first use, hands the same extractor back while
the configuration holds, and unloads the weights after the idle window
so RAM returns to the no-model floor. The next call after an unload
rebuilds (a measured second build; the footprint work records the
reload cost).

Cache key: the resolved backend name plus the config slices the factory
reads — the extraction block (backend, gliner model/revision/types,
ensemble), the graph leaves (extractor, fixture_dir, live_fallback),
the pool identity, and the profile seeds digest. Any change in those
builds a fresh extractor, never a stale one.

Idle unload is the DEFAULT and its window is a module constant, the same
shape as ``projections.wake.IDLE_WAIT_SECONDS`` — no config leaf, because
every leaf costs a lockstep row, a matrix row, and docs (design F4). The
unload runs on a one-shot daemon timer: it sleeps (zero CPU at rest) and
fires once. Build failures cache nothing — the fallback chain in
``tools/ingest_extract`` depends on seeing the real error.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from corpus_kb.extraction.protocol import Extractor

logger = logging.getLogger(__name__)

#: Idle seconds before the process drops the extractor (the weights).
#: The same shape as the F4 idle constant: module constant, no config leaf.
EXTRACTOR_IDLE_UNLOAD_SECONDS = 300.0

#: Cache entries held per process. Real runs touch two or three rungs.
_MAX_ENTRIES = 4


@dataclass
class _Entry:
    """One cached extractor with its idle-unload timer."""

    key: str
    extractor: Extractor
    last_used: float
    timer: threading.Timer | None = field(default=None, repr=False)


_lock = threading.Lock()
_entries: dict[str, _Entry] = {}


def cache_size() -> int:
    """How many extractors the process currently holds (testing, doctor)."""
    return len(_entries)


def reset_extractor_cache() -> None:
    """Drop every entry and cancel its timer (testing only)."""
    with _lock:
        for entry in _entries.values():
            if entry.timer is not None:
                entry.timer.cancel()
        _entries.clear()


def cached_extractor(
    backend: str,
    config: dict[str, Any],
    pool: Any,
    extra_examples: list[dict[str, Any]] | None,
    build: Callable[[], Extractor],
) -> Extractor:
    """Return the cached extractor for this identity, or build one.

    A cache hit refreshes the idle timer. A build failure propagates and
    caches nothing.
    """
    key = _cache_key(backend, config, pool, extra_examples)
    with _lock:
        entry = _entries.get(key)
        if entry is not None:
            entry.last_used = time.monotonic()
            _arm_unload(entry)
            return entry.extractor
    extractor = build()
    with _lock:
        _make_room(key)
        entry = _Entry(key=key, extractor=extractor, last_used=time.monotonic())
        _entries[key] = entry
        _arm_unload(entry)
    return extractor


def _cache_key(
    backend: str,
    config: dict[str, Any],
    pool: Any,
    extra_examples: list[dict[str, Any]] | None,
) -> str:
    """The stable identity of one extractor build."""
    graph = config.get("graph") if isinstance(config.get("graph"), dict) else {}
    assert isinstance(graph, dict)
    payload = {
        "backend": backend,
        "extraction": config.get("extraction"),
        "graph_extractor": graph.get("extractor"),
        "fixture_dir": graph.get("fixture_dir"),
        "live_fallback": graph.get("live_fallback"),
        "pool": id(pool),
        "extra_examples": extra_examples,
    }
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _make_room(key: str) -> None:
    """Evict the oldest idle entry while the cache is at capacity."""
    while len(_entries) >= _MAX_ENTRIES and key not in _entries:
        oldest = min(_entries.values(), key=lambda e: e.last_used)
        _drop(oldest.key)


def _arm_unload(entry: _Entry) -> None:
    """(Re)arm the one-shot daemon timer that drops the weights."""
    if entry.timer is not None:
        entry.timer.cancel()
    timer = threading.Timer(EXTRACTOR_IDLE_UNLOAD_SECONDS, _unload, args=(entry.key,))
    timer.daemon = True
    entry.timer = timer
    timer.start()


def _unload(key: str) -> None:
    """The timer fired: drop the extractor so RAM returns to the floor."""
    with _lock:
        entry = _entries.pop(key, None)
    if entry is not None:
        idle = time.monotonic() - entry.last_used
        logger.info("Extraction model dropped after %.0f idle seconds.", idle)


def _drop(key: str) -> None:
    entry = _entries.pop(key, None)
    if entry is not None and entry.timer is not None:
        entry.timer.cancel()
