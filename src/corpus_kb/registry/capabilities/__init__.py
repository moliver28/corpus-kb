"""The capability table (moving-parts design F1, ``src/corpus_kb/registry/capabilities/``).

One row per machine capability, with a read-only probe and a row-
contract provision. The doctor reads the table and prints the reused,
lazy, and missing lists; the Law 1 test walks every row; the Law 2
gate counts provision call sites OUTSIDE this package. Nothing here
starts a process the user did not start (Law 3).

The package imports light: the moved setup helpers (``provisions``)
pull the installer stack, so they load on first attribute use (PEP
562), not on import. The partition-entry hook imports ``probes`` only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.registry.capabilities.base import (
    INCOMPATIBLE,
    MISSING,
    PRESENT,
    SECTION5_KINDS,
    ProbeContext,
    ProvisionResult,
    Row,
)
from corpus_kb.registry.capabilities.row_provisions import (
    SPACY_MODEL_NAME,
    SPACY_MODEL_SHA256,
    SPACY_MODEL_URL,
    SPACY_MODEL_VERSION,
    ensure_spacy_model_sync,
    reset_spacy_attempt,
)
from corpus_kb.registry.capabilities.rows import capability_rows, reset_rows_cache
from corpus_kb.registry.capabilities.table import (
    CapabilityLists,
    all_rows,
    classify,
    probe_all,
    provision_if_missing,
    reset_probe_answers,
    reset_table_cache,
)

if TYPE_CHECKING:
    from corpus_kb.registry.capabilities.provisions import (
        install_extraction_weights,
        install_ollama_model,
        pull_models_consents,
        quickstart_pull_model,
        setup_compose_pull,
        setup_pull_models,
    )
    from corpus_kb.registry.capabilities.provisions_duckdb import (
        ensure_duckdb_extra,
        preinstall_extensions,
    )

_LAZY_NAMES = {
    "ensure_duckdb_extra",
    "install_extraction_weights",
    "install_ollama_model",
    "preinstall_extensions",
    "pull_models_consents",
    "quickstart_pull_model",
    "setup_compose_pull",
    "setup_pull_models",
}


def __getattr__(name: str) -> object:
    """The moved setup helpers load on first use (the installer stack)."""
    if name in _LAZY_NAMES:
        from corpus_kb.registry.capabilities import provisions, provisions_duckdb

        for module in (provisions, provisions_duckdb):
            if hasattr(module, name):
                return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "INCOMPATIBLE",
    "MISSING",
    "PRESENT",
    "SECTION5_KINDS",
    "SPACY_MODEL_NAME",
    "SPACY_MODEL_SHA256",
    "SPACY_MODEL_URL",
    "SPACY_MODEL_VERSION",
    "CapabilityLists",
    "ProbeContext",
    "ProvisionResult",
    "Row",
    "all_rows",
    "capability_rows",
    "classify",
    "ensure_duckdb_extra",
    "ensure_spacy_model_sync",
    "install_extraction_weights",
    "install_ollama_model",
    "preinstall_extensions",
    "probe_all",
    "provision_if_missing",
    "pull_models_consents",
    "quickstart_pull_model",
    "reset_probe_answers",
    "reset_rows_cache",
    "reset_spacy_attempt",
    "reset_table_cache",
    "setup_compose_pull",
    "setup_pull_models",
]
