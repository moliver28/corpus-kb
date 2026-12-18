"""The ``research.embedder config`` doctor check (moved from doctor_research).

Split out at the size ratchet's direction: the check grew a third
provider branch (``llamacpp``, the Wave 4 in-process seam) and the
hosting file sat at its line ceiling. The function keeps its name and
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


def embedder_check(config: dict[str, Any], pgml_installed: bool | None) -> ResearchCheck:
    """Validate research.embedder config against the 2560/1024 contract."""
    research_cfg = config.get("research", {}) or {}
    embedder_cfg = research_cfg.get("embedder", {}) or {}
    emb_cfg = config.get("embedding", {}) or {}
    provider = str(emb_cfg.get("provider", ""))
    model = str(emb_cfg.get("model", ""))
    try:
        dimensions = int(embedder_cfg.get("dimensions", EMBEDDING_DIMENSIONS))
    except (TypeError, ValueError):
        dimensions = 0
    if dimensions not in ALLOWED_PROMOTABLE_DIMENSIONS:
        allowed = " or ".join(str(d) for d in sorted(ALLOWED_PROMOTABLE_DIMENSIONS))
        return ResearchCheck(
            name="research.embedder config",
            status=STATUS_FAIL,
            detail=(
                f"research.embedder.dimensions={dimensions!r}. "
                f"Research embedders must emit {allowed} dims"
            ),
            fix=f"set research.embedder.dimensions: {EMBEDDING_DIMENSIONS} in config.yaml",
            doc=DOC_RESEARCH,
            embedding_dimensions=dimensions or None,
        )
    if provider == "pgml" and pgml_installed is False:
        return ResearchCheck(
            name="research.embedder config",
            status=STATUS_WARN,
            detail="provider=pgml but the pgml extension is absent. All research "
            "embeddings abstain (lexical-only retrieval)",
            fix=f"set embedding.provider: ollama and embedding.model to a "
            f">={RESEARCH_EMBEDDING_DIMENSIONS}-dim model (e.g. qwen3-embedding:8b-q8_0)",
            doc=DOC_RESEARCH,
            embedding_dimensions=dimensions,
        )
    if provider == "llamacpp":
        # The in-process runtime (Wave 4 seam): report file presence as a
        # setup fact. The probe verdict lives in machine.json (D1-D10).
        dll_dir = str(emb_cfg.get("llamacpp_dll_dir", "") or "")
        model_path = str(emb_cfg.get("llamacpp_model_path", "") or "")
        missing: list[str] = []
        if not dll_dir or not Path(dll_dir).is_dir():
            missing.append("the llama.cpp runtime directory")
        if not model_path or not Path(model_path).is_file():
            missing.append("the embedding GGUF file")
        if missing:
            return ResearchCheck(
                name="research.embedder config",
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
            name="research.embedder config",
            status=STATUS_OK,
            detail=f"provider=llamacpp model={model} dims={dimensions} runtime files present",
            doc=DOC_RESEARCH,
            embedding_dimensions=dimensions,
        )
    if provider == "ollama":
        try:
            emb_dims = int(emb_cfg.get("dimensions", 0))
        except (TypeError, ValueError):
            emb_dims = 0
        if 0 < emb_dims < RESEARCH_EMBEDDING_DIMENSIONS:
            return ResearchCheck(
                name="research.embedder config",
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
                name="research.embedder config",
                status=STATUS_WARN,
                detail="embedding.dimensions is not set. Research needs a model with "
                f">= {RESEARCH_EMBEDDING_DIMENSIONS} dims. nomic-embed-text emits "
                f"{NOMIC_EMBEDDING_DIMENSIONS} and would abstain",
                fix="set embedding.dimensions to the model's true dimensionality",
                doc=DOC_RESEARCH,
            )
    try:
        emb_dims = int(emb_cfg.get("dimensions", dimensions))
    except (TypeError, ValueError):
        emb_dims = dimensions
    return ResearchCheck(
        name="research.embedder config",
        status=STATUS_OK,
        detail=f"provider={provider} model={model} dims={emb_dims}",
        doc=DOC_RESEARCH,
        embedding_dimensions=emb_dims,
    )


__all__ = ["embedder_check"]
