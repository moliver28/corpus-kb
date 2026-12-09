"""The storage and weight-set capability rows (design section 5).

The DuckDB store file and its extensions, the Postgres server and
image, and the three weight-set rows whose downloads belong to their
own stacks (spaCy, docling, PaddleOCR-VL). The spaCy row is the one
required download corpus-kb itself provisions (partition entry, F1
scope 7); the others ride their stacks at first parse.
"""

from __future__ import annotations

import asyncio

from corpus_kb.registry.capabilities import probes, probes_system
from corpus_kb.registry.capabilities.base import (
    KIND_EXTENSION,
    KIND_FILE,
    KIND_IMAGE,
    KIND_MODEL,
    KIND_SERVICE,
    ProbeContext,
    ProvisionResult,
    Row,
    note_provision,
    on_backend,
    to_thread_provision,
)
from corpus_kb.registry.capabilities.row_provisions import (
    SPACY_MODEL_SHA256,
    SPACY_MODEL_VERSION,
    ensure_spacy_model_sync,
)


async def _install_fts_via_preinstall(_ctx: ProbeContext) -> ProvisionResult:
    """The fts provision rides the moved H8 helper (one INSTALL path)."""
    from corpus_kb.registry.capabilities.provisions_duckdb import preinstall_extensions

    code = await asyncio.to_thread(preinstall_extensions)
    if code == 0:
        return ProvisionResult(ok=True, note="the DuckDB extensions are installed.")
    return ProvisionResult(ok=False, note="the fts extension did not install; read the note above.")


async def _install_vss_via_preinstall(_ctx: ProbeContext) -> ProvisionResult:
    """The vss provision rides the same helper (vss is best-effort)."""
    from corpus_kb.registry.capabilities.provisions_duckdb import preinstall_extensions

    await asyncio.to_thread(preinstall_extensions)
    return ProvisionResult(ok=True, note="the vss install ran (best-effort).")


async def _compose_pull_provision(_ctx: ProbeContext) -> ProvisionResult:
    """The image provision rides the moved H5 helper (one compose pull)."""
    from corpus_kb.registry.capabilities.provisions import setup_compose_pull

    code = await asyncio.to_thread(setup_compose_pull, "docker compose", True, True)
    if code == 0:
        return ProvisionResult(ok=True, note="the compose images are pulled.")
    return ProvisionResult(ok=False, note="the compose pull failed; read the output above.")


def build_rows() -> tuple[Row, ...]:
    """The storage and weight-set rows, in the pinned order."""
    return (
        Row(
            id="spacy-en-core-web-sm",
            kind=KIND_MODEL,
            probe=probes.probe_spacy_model,
            provision=to_thread_provision(ensure_spacy_model_sync),
            reuse="unstructured loads it for tokenization",
            trigger="first-use:partitioning.partition",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            revision=SPACY_MODEL_VERSION,
            digest=SPACY_MODEL_SHA256,
            hint="the first text ingest downloads it (about 15 MB)",
        ),
        Row(
            id="docling-models",
            kind=KIND_MODEL,
            probe=probes.probe_docling_models,
            provision=note_provision("the docling stack downloads its models at the first parse"),
            reuse="DocumentConverter loads them for PDF parsing",
            trigger="first-use:ingestion.strategies.textbook_docling",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="install [docling]; the first parse downloads the models",
        ),
        Row(
            id="paddleocr-vl",
            kind=KIND_MODEL,
            probe=probes.probe_paddle_models,
            provision=note_provision(
                "transformers downloads PaddlePaddle/PaddleOCR-VL at the first parse"
            ),
            reuse="transformers loads it for the PDF parse",
            trigger="first-use:ingestion.strategies.textbook_paddle",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="install [ocr-vl]; the first parse downloads the weights (about 2 GB)",
        ),
        Row(
            id="duckdb-file",
            kind=KIND_FILE,
            probe=probes_system.probe_duckdb_file,
            provision=note_provision("run: corpus-kb setup --backend duckdb"),
            reuse="the DuckDB gateway opens it single-writer",
            trigger="first-use:storage",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            required=True,
            hint="run: corpus-kb setup --backend duckdb",
            applies=on_backend("duckdb"),
        ),
        Row(
            id="duckdb-fts",
            kind=KIND_EXTENSION,
            probe=lambda ctx: probes_system.probe_duckdb_extension(ctx, "fts"),
            provision=_install_fts_via_preinstall,
            reuse="the hybrid search fts index uses it",
            trigger="first-use:storage.duckdb_rag",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            required=True,
            hint="run: corpus-kb setup --backend duckdb (pre-installs it)",
            applies=on_backend("duckdb"),
        ),
        Row(
            id="duckdb-vss",
            kind=KIND_EXTENSION,
            probe=lambda ctx: probes_system.probe_duckdb_extension(ctx, "vss"),
            provision=_install_vss_via_preinstall,
            reuse="vector search screens use it",
            trigger="first-use:storage.duckdb_rag",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="optional; setup pre-installs it when online",
            applies=on_backend("duckdb"),
        ),
        Row(
            id="postgres-server",
            kind=KIND_SERVICE,
            probe=probes_system.probe_postgres_server,
            provision=note_provision("run: corpus-kb setup (the Postgres path)"),
            reuse="the asyncpg gateway opens it",
            trigger="first-use:storage",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            required=True,
            hint="run: corpus-kb setup (the Postgres path)",
            applies=on_backend("postgres"),
        ),
        Row(
            id="postgres-image",
            kind=KIND_IMAGE,
            probe=probes_system.probe_postgres_image,
            provision=_compose_pull_provision,
            reuse="the compose stack starts it",
            trigger="explicit",
            owner="F1",
            ollama_class=None,
            needs_vectors=None,
            hint="run: corpus-kb setup (pulls the compose stack)",
            applies=on_backend("postgres"),
        ),
    )


__all__ = ["build_rows"]
