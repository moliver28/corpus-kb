"""Storage backends for Corpus-KB.

Exports the public storage classes used by the ingest and search
pipelines. The driver modules load lazily (PEP 562 module
``__getattr__``): the DuckDB path (setup, quickstart, migrate, the SQL
gateway) must import ``corpus_kb.storage.*`` without asyncpg on the
machine — asyncpg moves to the ``[postgres]`` extra (perf program
W1-b), and every PG-only driver joins its lazy-import sweep.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .age_graph_store import AgeGraphStore, AgeUnavailableError
    from .graph_store import GraphStore, PostgresGraphStore
    from .llamaindex_backend import LlamaIndexPostgresBackend
    from .rag_backend import RagBackend, RetrievalResult

#: Public name -> owning submodule (relative). One lookup table serves
#: ``__getattr__`` and keeps ``__all__`` in lockstep with it.
_LAZY: dict[str, str] = {
    "AgeGraphStore": ".age_graph_store",
    "AgeUnavailableError": ".age_graph_store",
    "GraphStore": ".graph_store",
    "LlamaIndexPostgresBackend": ".llamaindex_backend",
    "PostgresGraphStore": ".graph_store",
    "RagBackend": ".rag_backend",
    "RetrievalResult": ".rag_backend",
}


def __getattr__(name: str) -> object:
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    return getattr(importlib.import_module(target, __name__), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY))


__all__ = [
    "AgeGraphStore",
    "AgeUnavailableError",
    "GraphStore",
    "LlamaIndexPostgresBackend",
    "PostgresGraphStore",
    "RagBackend",
    "RetrievalResult",
]
