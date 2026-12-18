"""The ``research.embedder config`` doctor check (moved from doctor_research).

Split out at the size ratchet's direction, then decomposed at the xenon
ratchet's direction: ``embedder_check`` orchestrates small per-concern
helpers (width guard, pgml arm, llamacpp arm, ollama arm, tail OK), each
well under the complexity ceiling. The function keeps its name and
contract; ``doctor_research`` re-exports it.

Providers covered:

- ``pgml``: warns when the pgml extension is absent (research embeddings
  abstain to lexical-only retrieval).
- ``llamacpp``: reports the runtime file presence (the DLL directory and
  the GGUF named in the config). The install probe's build verdict lives
  in ``machine.json``; doctor reports presence as a setup fact.
- ``ollama`` (default): warns when the model width sits below the
  research width; research embeddings never pad.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from corpus_kb._setup.doctor_checks import (
    DOC_RESEARCH,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_WARN,
    ResearchCheck,
)
from corpus_kb.dimensions import (
    EMBEDDING_DIMENSIONS,
    NOMIC_EMBEDDING_DIMENSIONS,
    RESEARCH_EMBEDDING_DIMENSIONS,
)
from corpus_kb.research.promotion import ALLOWED_PROMOTABLE_DIMENSIONS

_CHECK_NAME = "research.embedder config"


def _parse_dimensions(embedder_cfg: dict[str, Any]) -> int:
    """Read ``research.embedder.dimensions``; 0 when unusable."""
    try:
        return int(embedder_cfg.get("dimensions", EMBEDDING_DIMENSIONS))
    except (TypeError, ValueError):
        return 0


def _width_fail(dimensions: int) -> ResearchCheck | None:
    """FAIL when the research width sits outside the promotable set."""
    if dimensions in ALLOWED_PROMOTABLE_DIMENSIONS:
        return None
    allowed = " or ".join(str(d) for d in sorted(ALLOWED_PROMOTABLE_DIMENSIONS))
    return ResearchCheck(
        name=_CHECK_NAME,
        status=STATUS_FAIL,
        detail=(
            f"research.embedder.dimensions={dimensions!r}. "
            f"Research embedders must emit {allowed} dims"
        ),
        fix=f"set research.embedder.dimensions: {EMBEDDING_DIMENSIONS} in config.yaml",
        doc=DOC_RESEARCH,
        embedding_dimensions=dimensions or None,
    )


def _pgml_warn(provider: str, dimensions: int, pgml_installed: bool | None) -> ResearchCheck | None:
    """WARN when pgml is selected but the extension is absent."""
    if provider != "pgml" or pgml_installed is not False:
        return None
    return ResearchCheck(
        name=_CHECK_NAME,
        status=STATUS_WARN,
        detail="provider=pgml but the pgml extension is absent. All research "
        "embeddings abstain (lexical-only retrieval)",
        fix=f"set embedding.provider: ollama and embedding.model to a "
        f">={RESEARCH_EMBEDDING_DIMENSIONS}-dim model (e.g. qwen3-embedding:8b-q8_0)",
        doc=DOC_RESEARCH,
        embedding_dimensions=dimensions,
    )


def _llamacpp_missing_paths(emb_cfg: dict[str, Any]) -> list[str]:
    """The llamacpp runtime paths that are empty or absent on disk."""
    dll_dir = str(emb_cfg.get("llamacpp_dll_dir", "") or "")
    model_path = str(emb_cfg.get("llamacpp_model_path", "") or "")
    missing: list[str] = []
    if not dll_dir or not Path(dll_dir).is_dir():
        missing.append("the llama.cpp runtime directory")
    if not model_path or not Path(model_path).is_file():
        missing.append("the embedding GGUF file")
    return missing


def _llamacpp_check(emb_cfg: dict[str, Any], model: str, dimensions: int) -> ResearchCheck:
    """Report the in-process runtime's file presence as a setup fact.

    The probe verdict lives in machine.json (D1-D10); doctor reports
    whether the configured files are really there.
    """
    missing = _llamacpp_missing_paths(emb_cfg)
    if missing:
        return ResearchCheck(
            name=_CHECK_NAME,
            status=STATUS_WARN,
            detail="provider=llamacpp but "
            + " and ".join(missing)
            + " named in the config is missing. Embeddings fail at "
            "build time",
            fix="set embedding.llamacpp_dll_dir and "
            "embedding.llamacpp_model_path to real files, or set "
            "embedding.provider: ollama",
            doc=DOC_RESEARCH,
            embedding_dimensions=dimensions,
        )
    return ResearchCheck(
        name=_CHECK_NAME,
        status=STATUS_OK,
        detail=f"provider=llamacpp model={model} dims={dimensions} runtime files present",
        doc=DOC_RESEARCH,
        embedding_dimensions=dimensions,
    )


def _ollama_warn(emb_cfg: dict[str, Any], model: str) -> ResearchCheck | None:
    """WARN when an ollama model cannot serve the research width."""
    try:
        emb_dims = int(emb_cfg.get("dimensions", 0))
    except (TypeError, ValueError):
        emb_dims = 0
    if 0 < emb_dims < RESEARCH_EMBEDDING_DIMENSIONS:
        return ResearchCheck(
            name=_CHECK_NAME,
            status=STATUS_WARN,
            detail=f"model {model!r} emits {emb_dims} dims, below "
            f"{RESEARCH_EMBEDDING_DIMENSIONS}. "
            "Research embeddings abstain (never padded)",
            fix=f"set embedding.model to a >={RESEARCH_EMBEDDING_DIMENSIONS}-dim "
            "model (e.g. qwen3-embedding:8b-q8_0)",
            doc=DOC_RESEARCH,
            embedding_dimensions=emb_dims,
        )
    if emb_dims == 0:
        # Unset dimensions may fall below the research width (nomic is 768).
        return ResearchCheck(
            name=_CHECK_NAME,
            status=STATUS_WARN,
            detail="embedding.dimensions is not set. Research needs a model with "
            f">= {RESEARCH_EMBEDDING_DIMENSIONS} dims. nomic-embed-text emits "
            f"{NOMIC_EMBEDDING_DIMENSIONS} and would abstain",
            fix="set embedding.dimensions to the model's true dimensionality",
            doc=DOC_RESEARCH,
        )
    return None


def _tail_ok(emb_cfg: dict[str, Any], provider: str, model: str, dimensions: int) -> ResearchCheck:
    """The OK answer for widths that need no warning."""
    try:
        emb_dims = int(emb_cfg.get("dimensions", dimensions))
    except (TypeError, ValueError):
        emb_dims = dimensions
    return ResearchCheck(
        name=_CHECK_NAME,
        status=STATUS_OK,
        detail=f"provider={provider} model={model} dims={emb_dims}",
        doc=DOC_RESEARCH,
        embedding_dimensions=emb_dims,
    )


def embedder_check(config: dict[str, Any], pgml_installed: bool | None) -> ResearchCheck:
    """Validate research.embedder config against the 2560/1024 contract."""
    research_cfg = config.get("research", {}) or {}
    embedder_cfg = research_cfg.get("embedder", {}) or {}
    emb_cfg = config.get("embedding", {}) or {}
    provider = str(emb_cfg.get("provider", ""))
    model = str(emb_cfg.get("model", ""))
    dimensions = _parse_dimensions(embedder_cfg)
    guard = _width_fail(dimensions)
    if guard is not None:
        return guard
    pgml = _pgml_warn(provider, dimensions, pgml_installed)
    if pgml is not None:
        return pgml
    if provider == "llamacpp":
        return _llamacpp_check(emb_cfg, model, dimensions)
    if provider == "ollama":
        ollama = _ollama_warn(emb_cfg, model)
        if ollama is not None:
            return ollama
    return _tail_ok(emb_cfg, provider, model, dimensions)


__all__ = ["embedder_check"]
