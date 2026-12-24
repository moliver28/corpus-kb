"""Entry-point plugin rows for the analysis method register (issue #449).

Third-party packages contribute extra ``MethodRecord`` rows through the
``corpus_kb.method_register`` entry-point group. Each entry point loads
one row mapping, one ``MethodRecord``, or a sequence of them. A plugin
load failure logs one warning and is skipped, mirroring the ingestion
strategy and source-type registries; schema and graph conflicts in a
loaded row fail the merged register validation.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from corpus_kb.analysis.method_register import MethodRecord

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP: str = "corpus_kb.method_register"

_DISCOVERED: tuple[MethodRecord, ...] | None = None


def reset_plugin_cache() -> None:
    """Clear the per-process discovery cache (tests and reloads)."""
    global _DISCOVERED
    _DISCOVERED = None


def load_plugin_records() -> tuple[MethodRecord, ...]:
    """Validated plugin rows discovered once per process."""
    global _DISCOVERED
    if _DISCOVERED is None:
        _DISCOVERED = _discover_entry_point_records()
    return _DISCOVERED


def _discover_entry_point_records() -> tuple[MethodRecord, ...]:
    """Load plugin rows from the entry-point group (error-tolerant)."""
    loaded: list[MethodRecord] = []
    try:
        from importlib.metadata import entry_points

        plugins = entry_points(group=ENTRY_POINT_GROUP)
    except Exception as exc:  # metadata scan itself failed
        logger.warning("Method register entry-point scan failed: %s", exc)
        return ()
    for plugin in plugins:
        try:
            loaded.extend(_coerce_records(plugin.load()))
        except Exception as exc:
            logger.warning("Skipping broken method-register plugin %r: %s", plugin.name, exc)
    return tuple(loaded)


def _coerce_records(payload: object) -> list[MethodRecord]:
    """Normalize one entry-point payload to validated ``MethodRecord`` rows."""
    if isinstance(payload, (MethodRecord, dict)):
        items: Iterable[object] = [payload]
    elif isinstance(payload, (list, tuple)):
        items = payload
    else:
        raise TypeError("entry point must load a MethodRecord, mapping, or list of them")
    records: list[MethodRecord] = []
    for item in items:
        if isinstance(item, MethodRecord):
            records.append(item)
        elif isinstance(item, dict):
            records.append(MethodRecord.model_validate(item))
        else:
            raise TypeError("each plugin row must be a MethodRecord or mapping")
    return records
