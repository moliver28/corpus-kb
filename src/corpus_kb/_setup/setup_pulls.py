"""The pull steps setup runs concurrently (W1 install ease).

``docker compose pull`` and the Ollama model pulls are the two slow
network steps of ``corpus-kb setup``, so the installer runs them side by
side. The bodies moved into the capability table (moving-parts F1):
``corpus_kb.registry.capabilities.provisions`` owns them now, and this module
re-exports the names so the historical ``setup_pulls.<name>`` imports
and the ``install`` patch surfaces keep working.

Patch seam: collaborators (``setup_assets``, ``_run_cmd``, the
``setup_common`` Ollama tags probe, the ``ollama`` presence check)
resolve through their modules at CALL time, so tests patch them in one
place, exactly like the ``confirm`` seam.

E9 (owner decision 2026-12-04): when Ollama is installed but does not
answer the tags probe, the pulls SKIP and setup prints the two steps —
Start Ollama, then one ``corpus-kb models pull <model>`` per agreed
model. A pull never runs in that state, because ``ollama pull``
auto-starts the Ollama app on macOS and Windows (Law 3, L8).
"""

from __future__ import annotations

from corpus_kb.registry.capabilities.provisions import (
    IMAGE_PULL_TIMEOUT,
    collect_model_consents,
    install_ollama_model,
    pull_models_consents,
    setup_compose_pull,
    setup_pull_models,
)

__all__ = [
    "IMAGE_PULL_TIMEOUT",
    "collect_model_consents",
    "install_ollama_model",
    "pull_models_consents",
    "setup_compose_pull",
    "setup_pull_models",
]
