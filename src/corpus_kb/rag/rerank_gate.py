"""Process-lifetime gate for reranker models known to be missing.

A reranking stage pointed at a model that is not pulled pays the 404 and
the fallback cost on every search (about 2.1 s each, measured). After the
first "not found" answer for one (base_url, model) pair, the gate marks
the pair and every later call skips the attempt in silence. Pulling the
model takes effect after a restart.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_MISSING: set[tuple[str, str]] = set()


def is_known_missing(base_url: str, model: str) -> bool:
    """True after one "not found" answer for this endpoint and model."""
    return (base_url, model) in _MISSING


def mark_missing(base_url: str, model: str) -> None:
    """Record one "not found" answer for this endpoint and model.

    The first mark for a pair warns the remedy once; later calls stay
    silent, so an enabled reranking stage costs one warning, not one
    degraded search per call.
    """
    if (base_url, model) not in _MISSING:
        logger.warning(
            "Model %s is not pulled at %s. Rerank falls back to RRF order "
            "for the rest of this process. Fix: pull the model and restart, "
            "or set reranking.model to a pulled chat model, or set "
            'reranking.backend to "llamacpp" for true rerank scores.',
            model,
            base_url,
        )
    _MISSING.add((base_url, model))


def _reset() -> None:
    """Test hook: clear the memo table."""
    _MISSING.clear()
