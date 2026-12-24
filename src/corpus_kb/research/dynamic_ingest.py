"""Dynamic ingestion: file/dir/glob scanning with a two-key dedup (todo-11 (d)).

DEDUP KEYS ARE SEPARATE (r8):
  * file_sha256 over RAW FILE BYTES drives the `ingested_files` ledger —
    re-runs process ONLY new/changed files;
  * text_sha256 (normalized turn text) keys the content-addressed turn
    store — a changed file whose turns are unchanged still no-ops at the
    text layer.
The ledger is INGEST-OWNED operational state (mtime/size are not
event-derivable): EXCLUDED from the rebuild drop-set and lazily
reconstructed by idempotent re-scan (a missing row is simply re-ingested;
research_transcript_text dedup makes that safe).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    import asyncpg

from corpus_kb.domain.transcript import normalize_turn_text, text_sha256
from corpus_kb.research.conn import Store
from corpus_kb.research.transcript_parser import infer_source_type, parse_transcript
from corpus_kb.research.transcript_subtitles import FORMAT_SUFFIXES
from corpus_kb.storage.gateway import SqlGateway
from corpus_kb.storage.tenant_conn import tenant_connection

logger = logging.getLogger(__name__)

SUPPORTED_SUFFIXES = {".txt", ".md", ".csv", ".docx", ".json"} | set(FORMAT_SUFFIXES)
DEFAULT_WATCH_INTERVAL_S = 10


@dataclass
class IngestDecision:
    path: Path
    file_sha256: str
    skipped: bool
    reason: str = ""
    source_type: str = ""
    text_shas: list[str] = field(default_factory=list)


async def scan_path(path: Path) -> list[Path]:
    """Resolve a file, directory, or glob pattern into candidate files."""
    if path.is_file():
        return [path]
    if path.is_dir():
        return sorted(
            p for p in path.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES
        )
    parent = path.parent if path.parent.is_dir() else Path.cwd()
    return sorted(
        p for p in parent.glob(str(path)) if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES
    )


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def ledger_state(
    pool: asyncpg.Pool | SqlGateway, tenant_id: UUID, path: Path
) -> tuple[str | None, datetime | None, int | None]:
    async with tenant_connection(pool, tenant_id) as conn:
        row = await conn.fetchrow(
            "SELECT file_sha256, mtime, size FROM ingested_files "
            "WHERE tenant_id = $1 AND path = $2",
            str(tenant_id),
            str(path),
        )
    if row is None:
        return None, None, None
    return row["file_sha256"], row["mtime"], row["size"]


async def ledger_record(
    pool: Store,
    tenant_id: UUID,
    path: Path,
    sha: str,
    source_type: str,
    doc_id: UUID | None,
) -> None:
    stat = path.stat()
    async with tenant_connection(pool, tenant_id) as conn:
        await conn.execute(
            """
            INSERT INTO ingested_files
            (tenant_id, path, mtime, size, file_sha256, source_type, doc_id)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (tenant_id, path) DO UPDATE SET
                mtime = EXCLUDED.mtime, size = EXCLUDED.size,
                file_sha256 = EXCLUDED.file_sha256, source_type = EXCLUDED.source_type,
                doc_id = EXCLUDED.doc_id, ingested_at = NOW()
            """,
            str(tenant_id),
            str(path),
            datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            stat.st_size,
            sha,
            source_type,
            str(doc_id) if doc_id else None,
        )


async def ledger_doc_id(pool: Store, tenant_id: UUID, path: Path, sha: str) -> UUID | None:
    """The document id recorded for this exact file content, or None.

    Read-only sink-port probe (``UnitSink.unchanged_doc_id``): same ledger,
    same keys, one column. None means this path never ingested this content.
    """
    async with tenant_connection(pool, tenant_id) as conn:
        row = await conn.fetchrow(
            "SELECT doc_id FROM ingested_files "
            "WHERE tenant_id = $1 AND path = $2 AND file_sha256 = $3",
            str(tenant_id),
            str(path),
            sha,
        )
    if row is None or row["doc_id"] is None:
        return None
    return UUID(str(row["doc_id"]))


async def ledger_last_doc_id(pool: Store, tenant_id: UUID, path: Path) -> UUID | None:
    """The document id the ledger currently names for this path, or None.

    Path-scoped, ANY content (unlike :func:`ledger_doc_id`, which compares
    the hash): the reuse probe behind in-place re-ingest (issue #363). A
    changed file still belongs to the same source stream, so the previous
    doc id is what the handler rehydrates.
    """
    async with tenant_connection(pool, tenant_id) as conn:
        row = await conn.fetchrow(
            "SELECT doc_id FROM ingested_files WHERE tenant_id = $1 AND path = $2",
            str(tenant_id),
            str(path),
        )
    if row is None or row["doc_id"] is None:
        return None
    return UUID(str(row["doc_id"]))


async def documents_source_doc_id(pool: Store, tenant_id: UUID, source: str) -> UUID | None:
    """The research transcript document keyed on this resolved source, or None.

    Read-side fallback for the reuse probe (issue #370). Pre-#366 ledger
    rows can key a non-resolved path spelling. The documents row keys the
    resolved source. The parser filter keeps the probe on the research
    transcript path. Corpus documents keep their own aggregates.
    """
    async with tenant_connection(pool, tenant_id) as conn:
        row = await conn.fetchrow(
            "SELECT doc_id FROM documents "
            "WHERE tenant_id = $1 AND source = $2 "
            "AND source_type = 'transcript' "
            "AND parser_name = 'research.transcript_parser'",
            str(tenant_id),
            source,
        )
    if row is None or row["doc_id"] is None:
        return None
    return UUID(str(row["doc_id"]))


def turn_text_shas(turns_text: list[str]) -> list[str]:
    return [text_sha256(normalize_turn_text(t)) for t in turns_text]


async def plan_file(
    pool: asyncpg.Pool | SqlGateway,
    tenant_id: UUID,
    path: Path,
    force: bool = False,
) -> IngestDecision:
    """Decide whether a file needs (re)ingestion: file-hash ledger first."""
    # ONE IDENTITY PER SOURCE: the ledger keys the RESOLVED path, so two
    # spellings of one file (relative vs absolute, .. segments) probe and
    # write the same row (issue #363, close-out F-1).
    path = path.resolve()
    sha = file_sha256(path)
    if not force:
        seen_sha, _, _ = await ledger_state(pool, tenant_id, path)
        if seen_sha == sha:
            return IngestDecision(path, sha, skipped=True, reason="file-hash unchanged")
    turns = parse_transcript(path)
    return IngestDecision(
        path,
        sha,
        skipped=False,
        source_type=infer_source_type(path, turns.turns),
        text_shas=turn_text_shas([t.text for t in turns.turns]),
    )


async def watch_once(
    pool: asyncpg.Pool | SqlGateway,
    tenant_id: UUID,
    directory: Path,
    ingest_file: Callable[[Path], Awaitable[object]],
) -> int:
    """One drop-directory pass: detect new/changed files and INGEST each.

    Returns the number of files ingested this pass. Detection (file_sha256
    ledger) and ingestion share the caller's handler so a watched directory
    behaves exactly like a non-watch ingest.
    """
    ingested = 0
    for path in await scan_path(directory):
        decision = await plan_file(pool, tenant_id, path)
        if decision.skipped:
            continue
        logger.info("watch: ingesting %s", path)
        await ingest_file(path)
        ingested += 1
    return ingested


async def watch(
    pool: asyncpg.Pool | SqlGateway,
    tenant_id: UUID,
    directory: Path,
    interval_s: int = DEFAULT_WATCH_INTERVAL_S,
    ingest_file: Callable[[Path], Awaitable[object]] | None = None,
) -> None:
    """Tail a drop-directory forever (todo-20 --watch feed)."""
    if ingest_file is None:
        raise ValueError("watch requires an ingest_file callback")
    logger.info("watching %s (interval %ds)", directory, interval_s)
    while True:
        try:
            await watch_once(pool, tenant_id, directory, ingest_file)
            await asyncio.sleep(interval_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("watch scan failed: %s", exc)
            await asyncio.sleep(interval_s)
