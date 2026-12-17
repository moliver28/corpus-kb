"""Vector-write legs of the research embed path (split from _embed.py).

Writes 2560-dim vectors into the parallel ``embedding_2560`` column while
dual-writing the 1024-d MRL slice into ``embedding`` and the 256-d MRL slice
into ``embedding_256`` so 1024-plane readers remain readable (D5, SYNC-09).
Legacy 1024-dim vectors write ``embedding`` and ``embedding_256`` only.
"""

from __future__ import annotations

import math
from typing import Any

from corpus_kb.dimensions import EMBEDDING_DIMENSIONS, RESEARCH_EMBEDDING_DIMENSIONS
from corpus_kb.projections.research._common import opt_str
from corpus_kb.projections.research._embed import ResearchEmbedder, _slice_normalize
from corpus_kb.projections.research._exchanges_batch import apply_vector_updates_duck
from corpus_kb.research.chunking import build_context_prefix, speaker_label
from corpus_kb.research.conn import dialect_of, tenant_scope

__all__ = ["apply_unit_embeddings", "embed_exchange_texts", "turn_prefixes"]


def turn_prefixes(
    doc: Any, turns: list[dict[str, Any]], pseudonyms: dict[str, str | None]
) -> dict[str, str]:
    """Deterministic per-turn embed prefixes (todo-12, v5 5.2)."""
    if doc is None:
        return {}
    project = opt_str(doc["project_name"])
    title = opt_str(doc["title"])
    source_type = opt_str(doc["source_type"])
    prefixes: dict[str, str] = {}
    for turn in turns:
        label = str(turn.get("speaker", "unknown"))
        prefixes[str(turn["text_sha256"])] = build_context_prefix(
            project=project,
            doc_title=title,
            source_type=source_type,
            speaker=speaker_label(label, opt_str(turn.get("role")), pseudonyms.get(label)),
            timestamp=_turn_timestamp(turn),
        )
    return prefixes


def _turn_timestamp(turn: dict[str, Any]) -> str | None:
    t_start = turn.get("t_start")
    return f"{float(t_start):g}s" if t_start is not None else None


def _build_update(
    table: str, key_col: str, vector: list[float], duck: bool
) -> tuple[str, str, int, tuple[Any, ...]]:
    """Build the SQL UPDATE and vector binds for one unit or exchange row."""
    is_2560 = len(vector) == EMBEDDING_DIMENSIONS
    vec_1024 = _slice_normalize(vector, RESEARCH_EMBEDDING_DIMENSIONS) if is_2560 else vector
    lit_1024 = _vector_literal(vec_1024)
    dims = EMBEDDING_DIMENSIONS if is_2560 else RESEARCH_EMBEDDING_DIMENSIONS
    if duck:
        set_2560 = f",\n                    embedding_2560 = $9::FLOAT[{EMBEDDING_DIMENSIONS}]"
        extra: tuple[Any, ...] = (
            (_mrl_256_literal(vector), _vector_literal(vector))
            if is_2560
            else (_mrl_256_literal(vector),)
        )
        sql = f"""
                UPDATE {table} SET
                    embedding = $3::FLOAT[{RESEARCH_EMBEDDING_DIMENSIONS}],
                    embedding_256 = $8::FLOAT[256]{set_2560 if is_2560 else ""},
                    embedding_model = $4, model_revision = $5, dimensions = $6
                WHERE tenant_id = $1 AND doc_id = $2 AND {key_col} = $7
                """
        return sql, lit_1024, dims, extra

    clause_2560 = f",\n                    embedding_2560 = $8::halfvec({EMBEDDING_DIMENSIONS})"
    extra_clause = clause_2560 if is_2560 else ""
    extra = (_vector_literal(vector),) if is_2560 else ()
    sql = f"""
                UPDATE {table} SET
                    embedding = $3::vector,
                    embedding_256 = l2_normalize(subvector($3::vector, 1, 256)){extra_clause},
                    embedding_model = $4, model_revision = $5, dimensions = $6
                WHERE tenant_id = $1 AND doc_id = $2 AND {key_col} = $7
                """
    return sql, lit_1024, dims, extra


async def apply_unit_embeddings(
    store: Any,
    embedder: ResearchEmbedder,
    tenant_id: Any,
    doc_id: Any,
    texts_by_sha: dict[str, str],
    prefixes_by_sha: dict[str, str] | None = None,
) -> None:
    """Embed unit texts through the cache and maintain 2560/1024/256 columns.

    Wave 2b (DuckDB): the embedded rows land as ONE Arrow-table UPDATE
    (the per-row loop paid the ~0.8 ms-a-value bind law per vector).
    """
    duck = dialect_of(store).is_duckdb
    prefixes = prefixes_by_sha or {}
    keyed = []
    for text_sha, text in texts_by_sha.items():
        embed_text = f"{prefixes[text_sha]}\n{text}" if prefixes.get(text_sha) else text
        vector = await embedder.embed_cached(tenant_id, embed_text)
        if vector is None:
            continue
        dims = (
            EMBEDDING_DIMENSIONS
            if len(vector) == EMBEDDING_DIMENSIONS
            else RESEARCH_EMBEDDING_DIMENSIONS
        )
        keyed.append((text_sha, vector, embedder.model, embedder.model_revision, dims))
    if not keyed:
        return
    if duck:
        async with tenant_scope(store, tenant_id) as conn:
            await apply_vector_updates_duck(
                conn, tenant_id, doc_id, "research_units", "text_sha256", keyed
            )
        return
    for text_sha, vector, model, model_revision, dims in keyed:
        sql, lit_1024, dims, extra = _build_update("research_units", "text_sha256", vector, False)
        async with tenant_scope(store, tenant_id) as conn:
            await conn.execute(
                sql,
                str(tenant_id),
                str(doc_id),
                lit_1024,
                model,
                model_revision,
                dims,
                text_sha,
                *extra,
            )


async def embed_exchange_texts(
    store: Any,
    embedder: ResearchEmbedder,
    tenant_id: Any,
    doc_id: Any,
    texts_by_exchange_id: dict[int, str],
) -> int:
    """Embed exchange qa texts (prefix + qa_text) into research_exchanges.

    Wave 2b (DuckDB): one Arrow-table UPDATE carries the whole batch.
    """
    duck = dialect_of(store).is_duckdb
    keyed = []
    for exchange_id, embed_text in texts_by_exchange_id.items():
        vector = await embedder.embed_cached(tenant_id, embed_text)
        if vector is None:
            continue
        dims = (
            EMBEDDING_DIMENSIONS
            if len(vector) == EMBEDDING_DIMENSIONS
            else RESEARCH_EMBEDDING_DIMENSIONS
        )
        keyed.append((exchange_id, vector, embedder.model, embedder.model_revision, dims))
    if not keyed:
        return 0
    if duck:
        async with tenant_scope(store, tenant_id) as conn:
            return await apply_vector_updates_duck(
                conn, tenant_id, doc_id, "research_exchanges", "exchange_id", keyed
            )
    written = 0
    for exchange_id, vector, model, model_revision, dims in keyed:
        sql, lit_1024, dims, extra = _build_update(
            "research_exchanges", "exchange_id", vector, False
        )
        async with tenant_scope(store, tenant_id) as conn:
            result = await conn.execute(
                sql,
                str(tenant_id),
                str(doc_id),
                lit_1024,
                model,
                model_revision,
                dims,
                int(exchange_id),
                *extra,
            )
        written += 0 if str(result).endswith("0") else 1
    return written


def _vector_literal(vector: list[float]) -> str:
    """Compact no-space pgvector/varchar literal (the house format)."""
    return "[" + ",".join(f"{v:.9g}" for v in vector) + "]"


def _mrl_256_literal(vector: list[float]) -> str:
    """The 256-d MRL slice, L2-renormalized, as a compact vector literal."""
    sliced = vector[:256]
    norm = math.sqrt(sum(float(x) * float(x) for x in sliced))
    normalized = [float(x) / norm for x in sliced] if norm else [0.0] * len(sliced)
    return _vector_literal(normalized)
