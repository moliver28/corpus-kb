"""The locked pipeline stages (unified-ingestion Wave 2).

``_run_document_stages`` opens the ledger row, runs the stage callables
in order (prepare -> store+embed -> shadow -> extract -> atomize ->
result), and closes the ledger — all under the advisory lock the caller
(the plan stage, ``pipeline.plan.run_pipeline``) already holds.

One small module per stage: ``plan`` (strategy resolution and the
ChunkPlan), ``prepare`` (chunk identity and provenance), ``shadow`` (the
additive shadow tree), ``extract`` (extraction, cache, persistence),
``atomize`` (statement atoms), ``result`` (the run envelope), ``produce``
(the artifact run that packs the stage outputs). The store+embed stage
stays in ``tools/ingest_common.py``: its ``build_embedding_input`` call
site is pinned by a source-inspection test, so moving it is deferred to
Wave 3. Every name the tests monkeypatch (``PostgresIngestStore``,
``embed_chunks``, ``extract_with_fallback``, ``run_pipeline``) is
resolved through the ``ingest_common`` facade at CALL time via ``_ic()``,
so the historical patch seams keep working unchanged.

The canonical ``IngestDocument`` is built ONCE in ``plan`` and threaded
through every stage call; ``_run_document_stages`` is the document-first
orchestrator (the legacy keyword seam was removed — PR 280 F2).
"""

from __future__ import annotations

import contextlib
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

from ...ingestion.source_types import VISIBILITY_VALUES
from ...storage.document_content_sha import compute_content_sha, upsert_document_content_sha
from ...storage.gateway import SqlGateway
from ...storage.rag_backend import RagBackend
from ._facade import _ic
from .document import IngestDocument
from .envelope import _claimed_envelope, _envelope_from, _ledger_stages, _skipped_envelope
from .produce import _commit_document, _mirror_rag_backend, _produce_artifacts
from .sinks import ChunkSink, IngestSink

logger = logging.getLogger(__name__)

__all__ = ["_run_document_stages"]


async def _write_content_sha(
    ingest_store: object, tenant_id: str, document_id: str, text: str
) -> None:
    """Write the extracted document content hash for a real ingest store."""
    from corpus_kb.tools.ingest_store import PostgresIngestStore

    if isinstance(ingest_store, PostgresIngestStore):
        await upsert_document_content_sha(
            ingest_store.gateway, tenant_id, document_id, compute_content_sha(text)
        )


def _declared_visibility(config: dict[str, Any]) -> str | None:
    """The caller-declared visibility for typed external-site ingests."""
    value = ((config or {}).get("document") or {}).get("visibility")
    return value if value in VISIBILITY_VALUES else None


def _book_title(config: dict[str, Any]) -> str | None:
    """The per-book title from the config's ``ingestion`` block, or None.

    The queue worker forwards the row's ``title`` there (issue #222). The
    envelope carries the key only when a title was set, so the default
    ingest shape stays byte-identical. The store lifts the title into
    documents.title on the direct upsert; the Ingested event carries it
    to the projection's own upsert.
    """
    ingestion = config.get("ingestion")
    raw = ingestion.get("title") if isinstance(ingestion, dict) else None
    if not isinstance(raw, str):
        return None
    title = raw.strip()
    return title or None


def _stamp_chunk_file_paths(doc: IngestDocument) -> None:
    """Stamp the source path into each chunk's metadata (#638 F9).

    The plain file-ingest path records the source path per chunk, so
    the store's chunks.file_path column persists on both engines
    (ingest_batch reads ``chunk.metadata["file_path"]``). A text ingest
    has no file and stays unstamped. setdefault keeps any strategy-
    provided value.
    """
    if not doc.is_file:
        return
    for chunk in doc.chunks:
        chunk.metadata.setdefault("file_path", doc.path)


async def _run_document_stages(
    doc: IngestDocument,
    config: dict[str, Any],
    pg_pool: asyncpg.Pool | SqlGateway,
    tenant_id: str,
    rag_backend: RagBackend | None,
    validation_report: dict[str, Any] | None = None,
    validation_mode: str = "off",
    calibration_summary: dict[str, Any] | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Pipeline stages under the advisory lock: open the ledger, store, close.

    The store is resolved through the facade (``_ic().PostgresIngestStore``)
    and wrapped in the ``ChunkSink`` write port; every sink call is a
    one-line delegation to the store, so the write behavior is byte
    identical. ``doc.strategy`` (the resolved strategy name) only feeds the
    shadow hierarchy's boundary adapter choice.
    """
    ingest_store = _ic().PostgresIngestStore(pg_pool, tenant_id)
    ingest_sink: IngestSink = ChunkSink(ingest_store)
    _stamp_chunk_file_paths(doc)
    if project_id:
        # The project link (migrations 016/036) rides metadata into the
        # document row's JSON, next to the column stamps below (Track C3).
        doc.document.metadata["project_id"] = project_id
    # The per-book title (issue #222): documents.title is the durable
    # channel — the store upsert reads it behind a COALESCE guard — while
    # metadata["title"] is the transport into that upsert. One read, one
    # value, and the result envelope carries the same value.
    title = _book_title(config)
    if title is not None:
        doc.document.metadata["title"] = title
    declared = _declared_visibility(config)
    if declared is not None:
        doc.document.metadata["visibility"] = declared

    # Workspace attribution (W5-4, spec s3): a path under master.workspace_root
    # names its project; an unknown slug auto-registers the row. Storage never
    # moves and the link can never fail the ingest — same best-effort posture
    # as the project_id link below. The keys ride every envelope branch.
    from corpus_kb.master.attribution import master_cfg, slug_from_path
    from corpus_kb.master.state_store import note_activity, project_id_for_slug

    now = datetime.now(UTC)
    had_explicit = project_id is not None
    slug: str | None = None
    try:
        slug = slug_from_path(doc.path, str(master_cfg(config).get("workspace_root", "")))
        if slug and not had_explicit:
            project_id = await project_id_for_slug(pg_pool, tenant_id, slug)
    except Exception:
        slug = None
    if project_id:
        with contextlib.suppress(Exception):
            await note_activity(pg_pool, tenant_id, project_id, "ingest", now)
    scope = "project" if (slug and not had_explicit) else "none"

    # Hash-first dedupe (W4, F-06): the hash probe answers across path
    # spellings; the path probe stays as the fallback. The declared visibility
    # folds into BOTH probes, so a changed stamp re-ingests (P2).
    unchanged_doc = await ingest_sink.unchanged_hash_doc_id(doc.file_hash, declared)
    if unchanged_doc is None:
        unchanged_doc = await ingest_sink.unchanged_doc_id(doc.path, doc.file_hash, declared)
    if unchanged_doc is not None:
        origin = await ingest_store.document_origin_project(unchanged_doc)
        if project_id and origin != project_id:
            # The claim write happens BEFORE any chunk/embed/extract work:
            # reuse before re-ingest (spec s3). The origin document never
            # moves; membership rides the project_claims row.
            await ingest_store.claim_document(unchanged_doc, project_id, origin)
            return _claimed_envelope(
                doc, unchanged_doc, origin, project_slug=slug, project_scope=scope
            )
        return _skipped_envelope(doc, unchanged_doc, project_slug=slug, project_scope=scope)

    document_id, run_id = await ingest_sink.begin_run(doc.document, doc.file_hash)
    if project_id:
        # The project link (migrations 016/036/048) for ALL pipeline paths:
        # ledger, document row, and origin membership claim. All best effort.
        await ingest_store.set_run_project(run_id, project_id)
        await ingest_store.set_document_project(document_id, project_id)
        with contextlib.suppress(Exception):
            await ingest_store.claim_document(document_id, project_id, project_id)
    try:
        await _write_content_sha(ingest_store, tenant_id, document_id, doc.text)
        errors: list[str] = []
        artifacts = await _produce_artifacts(
            ingest_sink, doc, config, pg_pool, tenant_id, document_id, errors
        )
        if rag_backend is not None:
            await _mirror_rag_backend(rag_backend, doc, errors)
        await _commit_document(ingest_sink, doc, errors)

        stages = _ledger_stages(
            artifacts,
            errors,
            validation_report,
            validation_mode,
            calibration_summary,
            declared_visibility=declared,
        )

        # Close the ledger LAST — completed only when no stage recorded an
        # error; failed with the error text otherwise.
        await ingest_sink.finish_run(run_id, doc.file_hash, stages, errors)

        envelope = _envelope_from(
            doc, artifacts, errors, run_id, title, project_slug=slug, project_scope=scope
        )
        if project_id and envelope.get("status") in ("success", "partial"):
            # Track C3: raw content-addressed storage into the project's
            # raw table, with honest envelope keys.
            from .project_raw import attach_project_raw

            await attach_project_raw(
                envelope, doc.text, doc.path, doc.is_file, pg_pool, tenant_id, project_id
            )
        return envelope
    except BaseException as exc:
        # BaseException, not Exception: asyncio.CancelledError (watch-mode
        # Ctrl-C) is a BaseException in 3.11+ and must still close the
        # ledger row — a run cancelled mid-flight must never strand at
        # 'running'. fail_run is best-effort and never raises; the
        # cancellation (or any other BaseException) propagates unchanged.
        await ingest_sink.fail_run(run_id, f"{type(exc).__name__}: {exc}")
        raise
