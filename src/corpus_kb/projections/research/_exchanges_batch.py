"""The exchange-link + vector-update Arrow lanes (Wave 2b split).

``ExchangeProjector.on_exchanges_linked`` keeps the per-exchange reads;
this module lands the resolved tuples in three statements (one Arrow
INSERT, one id-resolve SELECT, one Arrow UPDATE for the unit links) and
the shared two-arm unit/exchange vector UPDATE lane.
"""

from __future__ import annotations

import math
from typing import Any
from uuid import UUID

from corpus_kb.dimensions import EMBEDDING_DIMENSIONS, RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.storage.duckdb_gateway import DuckDbGateway

# The per-exchange reads stay in the projector; this lane takes the
# resolved tuples and lands them in three statements.
_EXCHANGE_INSERT_COLUMNS = (
    "tenant_id",
    "doc_id",
    "seq",
    "q_unit_ids",
    "a_unit_ids",
    "topic_id",
    "link_method",
    "link_confidence",
    "link_score",
    "question_text",
    "qa_text",
    "stance",
    "term_origin",
)

_EXCHANGE_CONFLICT_SQL = (
    "ON CONFLICT (tenant_id, doc_id, seq) DO UPDATE SET"
    " q_unit_ids = EXCLUDED.q_unit_ids, a_unit_ids = EXCLUDED.a_unit_ids,"
    " topic_id = EXCLUDED.topic_id, link_method = EXCLUDED.link_method,"
    " link_confidence = EXCLUDED.link_confidence,"
    " link_score = EXCLUDED.link_score,"
    " question_text = EXCLUDED.question_text, qa_text = EXCLUDED.qa_text,"
    " stance = EXCLUDED.stance, term_origin = EXCLUDED.term_origin"
)

_EXCHANGE_RESOLVE_SQL = (
    "SELECT seq, exchange_id FROM research_exchanges WHERE tenant_id = $1 AND doc_id = $2"
)

_UNIT_LINK_ARROW_SQL = (
    "UPDATE research_units SET exchange_id = v.exchange_id FROM {view} v"
    " WHERE research_units.tenant_id = v.tenant_id"
    " AND research_units.doc_id = v.doc_id"
    " AND research_units.unit_id = v.unit_id"
)


async def link_exchanges_duck(
    conn: DuckDbGateway,
    tenant_id: UUID,
    doc_id: UUID,
    resolved: list[tuple[Any, ...]],
    prefix: str,
    embed_texts: dict[int, str],
) -> dict[int, str]:
    """One Arrow INSERT + one id SELECT + one unit-link UPDATE (Wave 2b).

    ``resolved`` items are the projector's per-exchange tuples: (seq,
    q_ids, a_ids, topic_id, link_method, link_confidence, link_score,
    question_text, qa_text, stance, term_origin). Exchange ids are
    engine-generated, so one SELECT resolves them by the unique
    (tenant, doc, seq) key, exactly what RETURNING answered per row.
    """
    rows = [
        {
            "tenant_id": str(tenant_id),
            "doc_id": str(doc_id),
            "seq": seq,
            "q_unit_ids": q_ids,
            "a_unit_ids": a_ids,
            "topic_id": topic_id,
            "link_method": link_method,
            "link_confidence": link_confidence,
            "link_score": link_score,
            "question_text": question_text,
            "qa_text": qa_text,
            "stance": stance,
            "term_origin": term_origin,
        }
        for (
            seq,
            q_ids,
            a_ids,
            topic_id,
            link_method,
            link_confidence,
            link_score,
            question_text,
            qa_text,
            stance,
            term_origin,
        ) in resolved
    ]
    await conn.arrow_insert(
        "research_exchanges",
        rows,
        casts={"link_score": "REAL"},
        conflict_sql=_EXCHANGE_CONFLICT_SQL,
    )
    id_rows = await conn.fetch(_EXCHANGE_RESOLVE_SQL, str(tenant_id), str(doc_id))
    id_by_seq = {int(row["seq"]): int(row["exchange_id"]) for row in id_rows}
    pairs = []
    for seq, q_ids, a_ids, _topic, _method, _conf, _score, _q, qa_text, _st, _to in resolved:
        exchange_id = id_by_seq.get(seq)
        if exchange_id is None:
            continue
        for unit_id in (*q_ids, *a_ids):
            pairs.append(
                {
                    "tenant_id": str(tenant_id),
                    "doc_id": str(doc_id),
                    "unit_id": unit_id,
                    "exchange_id": exchange_id,
                }
            )
        if qa_text:
            embed_texts[exchange_id] = prefix + "\n" + qa_text
    if pairs:
        await conn.arrow_update(_UNIT_LINK_ARROW_SQL, "research_units", pairs)
    return embed_texts


_UNIT_LINK_PG_SQL = """
                        UPDATE research_units SET exchange_id = $4
                        WHERE tenant_id = $1 AND doc_id = $2
                          AND unit_id = ANY($3::bigint[])
                        """

_EXCHANGE_UPSERT_PG_SQL = """
    INSERT INTO research_exchanges
    (tenant_id, doc_id, seq, q_unit_ids, a_unit_ids, topic_id,
     link_method, link_confidence, link_score, question_text, qa_text,
     stance, term_origin)
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
    ON CONFLICT (tenant_id, doc_id, seq) DO UPDATE SET
        q_unit_ids = EXCLUDED.q_unit_ids, a_unit_ids = EXCLUDED.a_unit_ids,
        topic_id = EXCLUDED.topic_id, link_method = EXCLUDED.link_method,
        link_confidence = EXCLUDED.link_confidence, link_score = EXCLUDED.link_score,
        question_text = EXCLUDED.question_text, qa_text = EXCLUDED.qa_text,
        stance = EXCLUDED.stance, term_origin = EXCLUDED.term_origin
    RETURNING exchange_id
    """


async def insert_exchange_pg(conn: Any, *values: Any) -> int | None:
    """Postgres lane, byte-identical: one upsert + RETURNING exchange_id."""
    row = await conn.fetchrow(_EXCHANGE_UPSERT_PG_SQL, *values)
    return int(row["exchange_id"]) if row is not None else None


_SET_TAIL = """
            embedding_model = v.embedding_model, model_revision = v.model_revision,
            dimensions = v.dimensions
        FROM {view} v
        WHERE {table}.tenant_id = v.tenant_id AND {table}.doc_id = v.doc_id
          AND {table}.{key_col} = v.row_key
        """

_VECTOR_UPDATE_2560_SQL = (
    """
        UPDATE {table} SET
            embedding = v.embedding,
            embedding_256 = v.embedding_256,
            embedding_2560 = v.embedding_2560,
        """
    + _SET_TAIL
)

_VECTOR_UPDATE_1024_SQL = (
    """
        UPDATE {table} SET
            embedding = v.embedding,
            embedding_256 = v.embedding_256,
        """
    + _SET_TAIL
)


def _arrow_vector_parts(vector: list[float]) -> dict[str, Any]:
    """Per-row Arrow values: the exact duck binds of ``_build_update``.

    The 1024 column takes the L2-renormalized MRL slice of a 2560-native
    vector (legacy vectors ride whole), the 256 column its renormalized
    slice, the 2560 plane stays NULL for legacy rows.
    """
    from corpus_kb.projections.research._embed import _slice_normalize

    is_2560 = len(vector) == EMBEDDING_DIMENSIONS
    vec_1024 = _slice_normalize(vector, RESEARCH_EMBEDDING_DIMENSIONS) if is_2560 else vector
    sliced = vector[:256]
    norm = math.sqrt(sum(float(x) * float(x) for x in sliced))
    return {
        "embedding": vec_1024,
        "embedding_256": [float(x) / norm for x in sliced] if norm else [0.0] * len(sliced),
        "embedding_2560": vector if is_2560 else None,
    }


async def apply_vector_updates_duck(
    conn: DuckDbGateway,
    tenant_id: UUID,
    doc_id: UUID,
    table: str,
    key_col: str,
    keyed_vectors: list[tuple[str | int, list[float], str, str | None, int]],
) -> int:
    """One Arrow-table UPDATE per width arm (2560 sets all planes).

    ``keyed_vectors`` items: (row_key, vector, model, model_revision,
    dimensions); legacy 1024 rows never touch the 2560 plane.
    """
    vector_columns = {
        "embedding": RESEARCH_EMBEDDING_DIMENSIONS,
        "embedding_256": 256,
        "embedding_2560": EMBEDDING_DIMENSIONS,
    }
    written = 0
    for template, want_2560 in (
        (_VECTOR_UPDATE_2560_SQL, True),
        (_VECTOR_UPDATE_1024_SQL, False),
    ):
        rows = [
            {
                "tenant_id": str(tenant_id),
                "doc_id": str(doc_id),
                "row_key": row_key,
                "embedding_model": model,
                "model_revision": model_revision,
                "dimensions": dims,
                **_arrow_vector_parts(vector),
            }
            for row_key, vector, model, model_revision, dims in keyed_vectors
            if (len(vector) == EMBEDDING_DIMENSIONS) is want_2560
        ]
        if not rows:
            continue
        sql = template.replace("{table}", table).replace("{key_col}", key_col)
        tag = await conn.arrow_update(sql, table, rows, vector_columns=vector_columns)
        written += int(tag.rsplit(" ", 1)[-1])
    return written
