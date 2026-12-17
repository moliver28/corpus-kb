"""Batched DuckDB write bodies for the research dual-write (Wave 2b, #759).

Every function takes the tenant-scoped session and lands a whole event's
rows as ONE Arrow-table statement (the per-row loops paid the ~0.8 ms-a-
value bind law, §12.3); Postgres keeps its loops (deferred #749).
Vectors ride Arrow ``fixed_size_list`` float32 into ``FLOAT[k]``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from corpus_kb.dimensions import EMBEDDING_DIMENSIONS, RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.storage.duckdb_gateway import DuckDbGateway

_TURN_TEXT_CONFLICT_SQL = "ON CONFLICT (tenant_id, text_sha256) DO NOTHING"

_SPEAKER_CONFLICT_SQL = (
    "ON CONFLICT (tenant_id, doc_id, raw_label) DO UPDATE SET"
    " role = EXCLUDED.role, role_basis = EXCLUDED.role_basis"
)

# The view carries `speaker_label`; the LEFT JOIN resolves it to the
# speakers-table id exactly like the per-row scalar subquery did. The
# REAL casts match the per-row insert's column types.
_UNITS_SELECT_SQL = """
        r.tenant_id, r.doc_id, r.project_id, s.speaker_id,
        r.seq, CAST(r.t_start AS REAL), CAST(r.t_end AS REAL), r.text,
        r.text_sha256, r.role_in_exchange, r.is_codable, r.turn_type,
        r.start_char, r.end_char
        FROM {view} r
        LEFT JOIN research_speakers s
          ON s.tenant_id = r.tenant_id AND s.doc_id = r.doc_id
         AND s.raw_label = r.speaker_label
        """

_UNITS_CONFLICT_SQL = (
    "ON CONFLICT (tenant_id, doc_id, seq) DO UPDATE SET"
    " project_id = EXCLUDED.project_id, speaker_id = EXCLUDED.speaker_id,"
    " t_start = EXCLUDED.t_start, t_end = EXCLUDED.t_end, text = EXCLUDED.text,"
    " text_sha256 = EXCLUDED.text_sha256,"
    " role_in_exchange = EXCLUDED.role_in_exchange,"
    " is_codable = EXCLUDED.is_codable, turn_type = EXCLUDED.turn_type,"
    " start_char = EXCLUDED.start_char, end_char = EXCLUDED.end_char"
)

#: The insert targets, in the joined SELECT's yield order (``speaker_id``
#: is the resolved speakers-table id; the view's ``speaker_label`` is a
#: helper key the target table lacks).
_UNIT_INSERT_COLUMNS = [
    "tenant_id",
    "doc_id",
    "project_id",
    "speaker_id",
    "seq",
    "t_start",
    "t_end",
    "text",
    "text_sha256",
    "role_in_exchange",
    "is_codable",
    "turn_type",
    "start_char",
    "end_char",
]


async def store_turn_texts_duck(
    conn: DuckDbGateway, tenant_id: UUID, texts_by_sha: dict[str, str], media_type: str
) -> int:
    """One Arrow INSERT for the content-addressed turn texts; landed count."""
    rows = [
        {
            "tenant_id": str(tenant_id),
            "text_sha256": text_sha,
            "text": text,
            "media_type": media_type,
        }
        for text_sha, text in texts_by_sha.items()
    ]
    tag = await conn.arrow_insert(
        "research_transcript_text", rows, conflict_sql=_TURN_TEXT_CONFLICT_SQL
    )
    return int(tag.rsplit(" ", 1)[-1])


async def upsert_speakers_duck(
    conn: DuckDbGateway, tenant_id: UUID, doc_id: UUID, turns: list[dict[str, Any]]
) -> None:
    """One Arrow upsert for the deduped speaker labels (last turn wins)."""
    by_label: dict[str, dict[str, Any]] = {}
    for turn in turns:
        by_label[str(turn.get("speaker", "unknown"))] = turn
    rows = [
        {
            "tenant_id": str(tenant_id),
            "doc_id": str(doc_id),
            "raw_label": label,
            "role": str(turn.get("role", "unknown")),
            "role_basis": turn.get("role_basis"),
        }
        for label, turn in by_label.items()
    ]
    await conn.arrow_insert("research_speakers", rows, conflict_sql=_SPEAKER_CONFLICT_SQL)


async def upsert_units_duck(
    conn: DuckDbGateway,
    tenant_id: UUID,
    doc_id: UUID,
    project_id: str | None,
    turns: list[dict[str, Any]],
    texts: dict[str, str],
) -> int:
    """One Arrow upsert for all units; the speaker join resolves ids."""
    rows = [
        {
            "tenant_id": str(tenant_id),
            "doc_id": str(doc_id),
            "project_id": project_id,
            "speaker_label": str(turn.get("speaker", "unknown")),
            "seq": int(turn["seq"]),
            "t_start": turn.get("t_start"),
            "t_end": turn.get("t_end"),
            "text": texts.get(str(turn["text_sha256"])),
            "text_sha256": str(turn["text_sha256"]),
            "role_in_exchange": str(turn.get("role_in_exchange", "other")),
            "is_codable": bool(turn.get("is_codable", True)),
            "turn_type": turn.get("turn_type"),
            "start_char": turn.get("start_char"),
            "end_char": turn.get("end_char"),
        }
        for turn in turns
    ]
    await conn.arrow_insert(
        "research_units",
        rows,
        columns=_UNIT_INSERT_COLUMNS,
        select_sql=_UNITS_SELECT_SQL,
        conflict_sql=_UNITS_CONFLICT_SQL,
    )
    return len(rows)


async def cache_put_duck(
    conn: DuckDbGateway,
    tenant_id: UUID,
    content_sha: str,
    model: str,
    model_revision: str,
    vec_1024: list[float],
    vector_2560: list[float] | None,
) -> None:
    """One-row Arrow put into embedding_cache (the 2560-native leg).

    The conditional DO UPDATE only fills a NULL ``embedding_2560``
    (first 2560 writer wins); legacy 1024 puts never carry the plane.
    """
    base: dict[str, Any] = {
        "tenant_id": str(tenant_id),
        "content_sha256": content_sha,
        "model": model,
        "model_revision": model_revision,
        "dim": RESEARCH_EMBEDDING_DIMENSIONS,
        "embedding": vec_1024,
    }
    if vector_2560 is not None:
        await conn.arrow_insert(
            "embedding_cache",
            [{**base, "embedding_2560": vector_2560}],
            vector_columns={
                "embedding": RESEARCH_EMBEDDING_DIMENSIONS,
                "embedding_2560": EMBEDDING_DIMENSIONS,
            },
            conflict_sql=(
                "ON CONFLICT (tenant_id, content_sha256, model, model_revision)"
                " DO UPDATE SET embedding_2560 = EXCLUDED.embedding_2560"
                " WHERE embedding_cache.embedding_2560 IS NULL"
            ),
        )
        return
    await conn.arrow_insert(
        "embedding_cache",
        [base],
        vector_columns={"embedding": RESEARCH_EMBEDDING_DIMENSIONS},
        conflict_sql="ON CONFLICT (tenant_id, content_sha256, model, model_revision) DO NOTHING",
    )
