"""Typed reader for the coding sweep knobs (SYNC-06 #748).

The bank feeds the ``research.coding.*`` block through the config
defaults merge (``config._apply_typed_module_defaults``), so the YAML
files, ``config.py`` and this reader cannot drift. The
measurement-settings bank stays measurement-only; this block is sweep
plumbing, not measurement.
"""

from __future__ import annotations

from typing import Any

#: The dotted config path the batch worker count reads.
_CODING_CONCURRENCY_KEY = "research.coding.concurrency"

CODING_SWEEP_CONFIG_DEFAULTS: dict[str, Any] = {
    "concurrency": 1,
}


def coding_concurrency(config: dict[str, Any] | None = None) -> int:
    """Worker count for one coding cell batch (``research.coding.concurrency``).

    1 keeps the sequential dispatch; higher values bound the concurrent
    coder calls. A non-int or a value under 1 raises ``ValueError``.
    """
    cfg = config
    if cfg is None:
        from corpus_kb.config import load_config

        cfg = load_config()
    research = cfg.get("research") if isinstance(cfg, dict) else None
    coding = research.get("coding") if isinstance(research, dict) else None
    value = coding.get("concurrency") if isinstance(coding, dict) else None
    if value is None:
        return int(CODING_SWEEP_CONFIG_DEFAULTS["concurrency"])
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{_CODING_CONCURRENCY_KEY} must be a positive int; got {value!r}")
    if value < 1:
        raise ValueError(f"{_CODING_CONCURRENCY_KEY} must be 1 or more; got {value}")
    return value
