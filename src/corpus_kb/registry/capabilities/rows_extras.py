"""The optional pip-extra capability rows (design section 5).

One row per user-facing extra (the ``dev`` contributor extra is not a
capability). The probe is one ``find_spec`` check on the extra's
marker module; the provision rides the layout-aware installer (the
same command ``setup`` prints). ``ml`` and ``latechunk`` are registry
rows (W1-d) and do not repeat here.
"""

from __future__ import annotations

from corpus_kb.registry.capabilities import probes
from corpus_kb.registry.capabilities.base import (
    KIND_PYTHON_EXTRA,
    AppliesFn,
    ProbeContext,
    ProvisionResult,
    Row,
    on_backend,
)
from corpus_kb.registry.capabilities.row_provisions import extra_install_result

#: extra id -> (marker module, description, required on its backend).
EXTRA_MARKERS: dict[str, tuple[str, str, bool]] = {
    "extra:duckdb": ("duckdb", "the DuckDB engine package", True),
    "extra:postgres": ("asyncpg", "the Postgres driver stack", True),
    "extra:docling": ("docling", "the docling PDF parser", False),
    "extra:ocr-vl": ("pypdfium2", "the PaddleOCR-VL PDF stack", False),
    "extra:setfit": ("setfit", "the SetFit classifier", False),
    "extra:quality": ("sentence_transformers", "the LaBSE translation scorer", False),
    "extra:code": ("tree_sitter", "the AST code chunker", False),
    "extra:semchunk": ("semchunk", "the token-window chunker", False),
    "extra:dedup": ("datasketch", "the near-duplicate screen", False),
    "extra:inductive": ("umap", "the inductive cluster screens", False),
    "extra:topics": ("bertopic", "the topic model", False),
    "extra:classify": ("sklearn", "the tier-A classifier", False),
    "extra:tune": ("peft", "the extractor tuning stack", False),
    "extra:calibrate": ("ranx", "the calibrate sweep ranker", False),
    "extra:eval": ("deepeval", "the eval harness", False),
    "extra:notebook": ("marimo", "the notebook server", False),
    "extra:otel": ("opentelemetry", "the tracing SDK", False),
    "extra:langextract": ("langextract", "the LLM extraction backend", False),
    "extra:graphqlite": ("graphqlite", "the graph query layer", False),
    "extra:pynvml": ("pynvml", "the NVIDIA VRAM reader", False),
    "extra:scan": ("pypdf", "the PDF scanner", False),
    "extra:llamaindex": ("llama_index", "the LlamaIndex bridge", False),
    "extra:ui": ("uvicorn", "the browser UI server stack", False),
}


def _applies(extra_id: str) -> AppliesFn | None:
    """Backend-bound extras apply only on their backend; others always."""
    if extra_id == "extra:duckdb":
        return on_backend("duckdb")
    if extra_id == "extra:postgres":
        return on_backend("postgres")
    return None


def _extra_row(extra_id: str) -> Row:
    """One pip extra row: find_spec probe, layout installer provision."""
    marker, description, required = EXTRA_MARKERS[extra_id]
    name = extra_id[len("extra:") :]

    async def _probe(ctx: ProbeContext) -> str:
        return await probes.probe_extra(ctx, marker)

    async def _provision(_ctx: ProbeContext) -> ProvisionResult:
        import asyncio

        return await asyncio.to_thread(extra_install_result, name)

    return Row(
        id=extra_id,
        kind=KIND_PYTHON_EXTRA,
        probe=_probe,
        provision=_provision,
        reuse=f"imported when the feature runs ({description})",
        trigger="explicit",
        owner="F1",
        required=required,
        hint=f'run: pip install "corpus-kb[{name}]" (or setup)',
        applies=_applies(extra_id),
        ollama_class=None,
        needs_vectors=None,
    )


def build_rows() -> tuple[Row, ...]:
    """The extra rows, in the declared marker-map order."""
    return tuple(_extra_row(extra_id) for extra_id in EXTRA_MARKERS)


__all__ = ["EXTRA_MARKERS", "build_rows"]
