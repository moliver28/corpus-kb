"""The ``corpus-kb models`` handlers (perf program W1-d).

ONE handler per operation, every surface routes through it (zero-drift
rule 1): ``models_pull`` provisions one target, ``models_list`` renders
the registry with installed state and RAM/disk costs, ``models_use``
flips the configured model through the write-back seam after the
dimension guard. The envelopes are the rows in
``contracts/catalogue_models.py``; the CLI/HTTP surfaces are thin
adapters. All strings are plain English (ASD-STE100).
"""

from __future__ import annotations

from typing import Any

from corpus_kb.models import ops
from corpus_kb.models.registry import REGISTRY

DEFAULT_LIST_LIMIT = 100


async def models_pull(pool: Any, config: dict[str, Any], target: str = "") -> dict[str, Any]:
    """Provision ONE model or extra: {status, target, provider, notes}.

    An empty target is the honest idle outcome — the parity harness and
    accidental calls never start a multi-gigabyte download; a real pull
    names its target explicitly. ``latechunk`` provisions BOTH the pip
    extra and the configured embedding model's HuggingFace twin (W2-c):
    the late-chunk model IS ``embedding.model``.
    """
    del pool  # the models family needs no database
    if not target:
        return {
            "status": "idle",
            "target": "",
            "provider": "",
            "notes": (
                "Name a target to pull (corpus-kb models list shows the ids:"
                " embedding, llm, minimal-llm, reranker, gliner, relex, ml,"
                " latechunk, setfit, labse). Nothing was downloaded."
            ),
        }
    hf_repo: str | None = None
    if target == "latechunk":
        hf_repo = _latechunk_hf_repo(config)
    status, provider, note = await ops.pull_model(target, hf_repo=hf_repo)
    if target == "latechunk" and hf_repo is None:
        note = (
            f"{note} No HF twin for the configured embedding model;"
            " the extra is installed and late chunking stays inactive"
            " until embedding.model is a qwen3-embedding* tag."
        )
    return {"status": status, "target": target, "provider": provider, "notes": note}


def _latechunk_hf_repo(config: dict[str, Any]) -> str | None:
    """The HF twin of the configured embedding model, or None when unknown."""
    from corpus_kb.errors import ConfigError
    from corpus_kb.rag.embedder import DEFAULT_EMBEDDING_MODEL
    from corpus_kb.rag.embedders.late_chunk_models import resolve_late_chunk_profile

    embedding = (config or {}).get("embedding") or {}
    model = str(embedding.get("model", DEFAULT_EMBEDDING_MODEL))
    try:
        return resolve_late_chunk_profile(model).hf_repo
    except ConfigError:
        return None


async def models_list(
    pool: Any, config: dict[str, Any], limit: int = DEFAULT_LIST_LIMIT
) -> dict[str, Any]:
    """Render the registry with installed state and costs."""
    del pool, config  # no database
    present = await ops.installed_ids()
    rows = []
    for spec in REGISTRY[:limit]:
        rows.append(
            {
                "id": spec.id,
                "kind": spec.kind,
                "provider": spec.provider,
                "target": spec.target,
                "installed": spec.id in present,
                "pullable": spec.pullable,
                "native_dims": spec.native_dims,
                "ram_gb": spec.ram_gb,
                "disk_gb": spec.disk_gb,
                "description": spec.description,
            }
        )
    return {
        "status": "success",
        "models": rows,
        "installed_count": sum(1 for row in rows if row["installed"]),
        "count": len(rows),
    }


async def models_use(pool: Any, config: dict[str, Any], target: str = "") -> dict[str, Any]:
    """Flip the configured model after the dimension guard."""
    del pool, config  # no database
    if not target:
        return {
            "status": "idle",
            "model": "",
            "refused_reason": "",
            "fix": "Name a model id (corpus-kb models list shows the ids).",
            "notes": "",
        }
    from corpus_kb._setup.config_writeback import config_write_target

    status, model, note = await ops.use_model(target, config_write_target())
    refused_reason = note if status == "refused" else ""
    fix = note if status in ("refused", "unknown_target", "error") else ""
    return {
        "status": status,
        "model": model,
        "refused_reason": refused_reason,
        "fix": fix,
        "notes": "" if fix else note,
    }


__all__ = ["DEFAULT_LIST_LIMIT", "models_list", "models_pull", "models_use"]
