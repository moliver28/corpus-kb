"""The capability probes: read-only answers with bounded waits.

Every probe only reads. A probe that cannot run (the module it needs is
absent, the host does not answer) returns ``missing`` with no wait past
its budget. Shared answers live on the context: the Ollama tags probe
runs once per process and feeds the server row and every Ollama model
row (computes-once, design F1; review R26).
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
from pathlib import Path

from corpus_kb.capabilities.base import MISSING, PRESENT, ProbeContext

#: One bounded wait for the Ollama tags probe (the doctor's own budget).
OLLAMA_PROBE_TIMEOUT_S = 3.0

#: One bounded wait for a docker/cosign executable probe.
EXEC_PROBE_TIMEOUT_S = 5.0

#: The Postgres image the compose stack pins (compose.yaml).
POSTGRES_IMAGE = "ghcr.io/moliver28/corpus-kb-postgres:0.1.0-pg17"

_HUB_CACHE = Path.home() / ".cache" / "huggingface" / "hub"

_tags_cache: set[str] | None = None
_tags_answered: bool = False


def reset_probe_cache() -> None:
    """Test seam: clear the per-process tags answer."""
    global _tags_cache, _tags_answered
    _tags_cache = None
    _tags_answered = False


async def _ollama_tags(base_url: str) -> set[str] | None:
    """One ``GET {base_url}/api/tags`` per process: the present tags.

    ``None`` means Ollama did not answer (setup_common's shared probe;
    every caller skips on None and never pulls — Law 3).
    """
    global _tags_cache, _tags_answered
    if _tags_answered:
        return _tags_cache
    from corpus_kb._setup.setup_common import ollama_present_models

    _tags_cache = await asyncio.to_thread(ollama_present_models, base_url)
    _tags_answered = True
    return _tags_cache


def _embedding_base_url(config: dict[str, object]) -> str:
    """The configured ``embedding.base_url``, or the shipped default."""
    from corpus_kb._setup.install import DEFAULT_OLLAMA_URL

    embedding = config.get("embedding")
    if isinstance(embedding, dict):
        configured = embedding.get("base_url")
        if isinstance(configured, str) and configured:
            return configured
    return DEFAULT_OLLAMA_URL


def module_present(name: str) -> bool:
    """One ``find_spec`` check: the importable-package probe."""
    return importlib.util.find_spec(name) is not None


def hub_weights_present(repo_id: str) -> bool:
    """True when the HuggingFace hub cache holds weights for ``repo_id``."""
    if not _HUB_CACHE.exists():
        return False
    return any(_HUB_CACHE.glob(f"models--{repo_id.replace('/', '--')}*"))


async def ollama_pull_blocked(target: str) -> tuple[bool, str]:
    """Law 3's worked case: may ``ollama pull <target>`` run right now?

    The pull command auto-starts the Ollama app on macOS and Windows,
    so it must never run while no server answers. Returns (blocked,
    note); the note names the two steps.
    """
    import shutil

    from corpus_kb._setup.setup_common import ollama_present_models

    present = await asyncio.to_thread(ollama_present_models, _embedding_base_url(_config()))
    if present is None and shutil.which("ollama") is not None:
        return True, (
            "Ollama is installed but no server answered. Start Ollama, then"
            f" run: corpus-kb models pull {target}"
        )
    return False, ""


def _config() -> dict[str, object]:
    """The runtime config the pull probe reads (embedding.base_url)."""

    env = os.environ.get("OLLAMA_HOST", "").strip()
    if env:
        base = env if "://" in env else f"http://{env}"
        return {"embedding": {"base_url": base}}
    return {}


def probe_spacy_present_sync() -> bool:
    """Sync form of the spaCy probe for the partition-entry hook."""
    return module_present("en_core_web_sm")


async def probe_ollama_server(ctx: ProbeContext) -> str:
    """The Ollama server row: does the tags endpoint answer?"""
    if ctx.ollama_ok is True:
        return PRESENT
    tags = await _ollama_tags(_embedding_base_url(ctx.config))
    return PRESENT if tags is not None else MISSING


async def probe_ollama_model(ctx: ProbeContext, target: str) -> str:
    """One Ollama model row: is the tag in the tags answer?"""
    tags = await _ollama_tags(_embedding_base_url(ctx.config))
    if tags is None:
        return MISSING
    return PRESENT if target in tags else MISSING


async def probe_hf_weights(ctx: ProbeContext, repo_id: str) -> str:
    """One HuggingFace weight set: is it in the hub cache?"""
    return PRESENT if hub_weights_present(repo_id) else MISSING


async def probe_extra(ctx: ProbeContext, marker: str) -> str:
    """One pip extra: does its marker module import-resolve?"""
    return PRESENT if module_present(marker) else MISSING


async def probe_spacy_model(ctx: ProbeContext) -> str:
    """The spaCy ``en_core_web_sm`` row: does the package resolve?

    The model installs as a plain distribution, so ``find_spec`` answers
    without importing spaCy (a spaCy import costs about a second).
    """
    return PRESENT if module_present("en_core_web_sm") else MISSING


async def probe_docling_models(ctx: ProbeContext) -> str:
    """The docling model row: hub-cache markers the docling stack writes."""
    if not _HUB_CACHE.exists():
        return MISSING
    return PRESENT if any(_HUB_CACHE.glob("models--docling*")) else MISSING


async def probe_paddle_models(ctx: ProbeContext) -> str:
    """The PaddleOCR-VL row: hub-cache markers ``from_pretrained`` writes."""
    return PRESENT if hub_weights_present("PaddlePaddle/PaddleOCR-VL") else MISSING


async def probe_libmagic(ctx: ProbeContext) -> str:
    """The native libmagic row: the ``magic`` package resolves.

    ``find_spec`` only: loading the library can hang a broken install,
    and a probe never hangs (the audit's U3 stays UNKNOWN for the
    native story; this row answers the shipped ``python-magic-bin``).
    """
    return PRESENT if module_present("magic") else MISSING


async def probe_gpu(ctx: ProbeContext) -> str:
    """The GPU row (probe only): an NVIDIA toolchain on PATH."""
    return PRESENT if shutil.which("nvidia-smi") is not None else MISSING


async def probe_torch(ctx: ProbeContext) -> str:
    """The torch row (M6): the package resolves."""
    return PRESENT if module_present("torch") else MISSING
