"""Shared seam resolver and pull probes for the setup split modules (issue #472).

The setup leaves resolve their collaborators (the confirmation prompt,
the pull steps, the extension check) through the install module at call
time. This keeps the ``install.<name>`` test patches working. A static
import of the install module would rebuild the old import cycle, so the
resolver below reads the module from ``sys.modules`` instead of
importing it (issue #458): no import edge points back at ``install``.

The model-pull probes at the bottom (``embedding_base_url`` and
``ollama_present_models``, issue #634) live here so every pull site —
the setup models step and the legacy install step — can share one
``/api/tags`` handler without new inter-leaf imports.

This module imports nothing from ``corpus_kb._setup``. Every setup
module may import from it without a cycle.
"""

from __future__ import annotations

import sys
from collections.abc import Awaitable
from typing import Any, Protocol, cast

import httpx

#: The shipped local Ollama endpoint (the config-first installer default).
DEFAULT_OLLAMA_URL = "http://localhost:11434"

#: The module the call-time seams resolve through.
_INSTALL_MODULE = "corpus_kb._setup.install"

#: The tags probe keeps the doctor's 3-second probe budget.
OLLAMA_PROBE_TIMEOUT = 3.0


class InstallSurface(Protocol):
    """The install-module members the setup leaves resolve at call time."""

    DEFAULT_OLLAMA_URL: str

    def confirm(self, step: str) -> bool:
        """Ask the user to confirm one setup step."""
        ...

    def check_extensions(
        self, connection_string: str
    ) -> Awaitable[dict[str, tuple[bool, str]] | None]:
        """Probe the Postgres extensions that migrations 004/005 need."""
        ...

    def check_ollama(self, base_url: str) -> Awaitable[tuple[bool, str]]:
        """Probe the Ollama tags endpoint."""
        ...

    def check_postgres(self, connection_string: str) -> Awaitable[tuple[bool, str]]:
        """Probe the Postgres DSN with a bounded wait."""
        ...

    def detect_profile(self) -> dict[str, Any]:
        """Detect the machine profile (OS, Python, RAM, VRAM)."""
        ...

    def load_installer_profiles(self, config: dict[str, Any]) -> dict[str, Any]:
        """Load the installer profile table for one config."""
        ...

    def load_config(self) -> dict[str, Any]:
        """Load the installer config (config-first; see ``install.load_config``)."""
        ...

    def collect_model_consents(self) -> list[tuple[str, bool]]:
        """Ask every model-download consent question on one thread."""
        ...

    def setup_compose_pull(self, compose_cmd: str, apply: bool, agreed: bool | None = None) -> int:
        """Pull the compose stack images when confirmed."""
        ...

    def setup_pull_models(self, apply: bool, consents: list[tuple[str, bool]] | None = None) -> int:
        """Pull the Ollama models when confirmed."""
        ...

    def install_extraction_weights(self, apply: bool) -> int:
        """Pre-pull the GLiNER2 + Relex weights when confirmed."""
        ...

    def _verify_postgres_image(self, image: str, skip_verify: bool) -> None:
        """Verify the Postgres image signature unless skipped."""
        ...


def install_surface() -> InstallSurface:
    """Return the install module for the call-time patch seams.

    ``install`` is the entry point for every setup and doctor command,
    and a test that patches ``install.<name>`` imports it first, so the
    module is already in ``sys.modules`` when a seam runs. Looking it up
    there keeps the ``install.<name>`` patch surface working without an
    import edge back to ``install`` (the edge CodeQL reports as a cycle,
    issue #458).
    """
    module = sys.modules.get(_INSTALL_MODULE)
    if module is None:
        raise RuntimeError(
            f"{_INSTALL_MODULE} is not imported; import it before using a setup seam"
        )
    return cast(InstallSurface, module)


def embedding_base_url() -> str:
    """The config-first ``embedding.base_url``, or the shipped Ollama default.

    The installer reads config.yaml as-is on purpose (review F-1), so the
    tags probe aims at the same Ollama the setup banner and the doctor
    name — not at a runtime environment override.
    """
    install = install_surface()
    config = install.load_config()
    embedding = config.get("embedding", {})
    return str(embedding.get("base_url", install.DEFAULT_OLLAMA_URL))


def ollama_present_models(base_url: str) -> set[str] | None:
    """One ``GET {base_url}/api/tags``: the set of present model tags.

    None means Ollama did not answer, so callers must not skip anything
    (the doctor's probe pattern; ``check_ollama`` stays the reachability
    probe). A malformed payload yields an empty set: checked, none present.
    """
    tags_url = f"{base_url.rstrip('/')}/api/tags"
    try:
        response = httpx.get(tags_url, timeout=OLLAMA_PROBE_TIMEOUT)
        body: object = response.json()
    except (httpx.HTTPError, OSError, ValueError):
        return None
    models = body.get("models") if isinstance(body, dict) else None
    if not isinstance(models, list):
        return set()
    return {
        entry["name"]
        for entry in models
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
