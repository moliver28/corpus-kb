"""DuckDB shadow-tree write lane (Wave 2b, sibling of shadow_writer).

``ShadowIngestWriter.store_tree`` keeps the one-writer, both-backends
contract; this module holds the DuckDB body so both files stay under the
250-line soft limit (the ``duckdb_store_batch`` precedent). The vectors
ride Arrow ``fixed_size_list<float32>[1024]`` columns straight into the
``FLOAT[1024]`` column — no string literal, no per-row bind.

The engine generates the shadow ids, so each level's ids resolve through
one SELECT on the metadata ``key`` after its batch insert (children need
their parent's id for the self-referencing ``parent_id`` FK). Insert
order stays parents, then chunks, then children, inside ONE scope, so
the same-transaction FK visibility the per-row loop relied on holds.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from corpus_kb.chunking.hierarchy_tree import LEVEL_CHILD, LEVEL_CHUNK, LEVEL_PARENT
from corpus_kb.dimensions import RESEARCH_EMBEDDING_DIMENSIONS

if TYPE_CHECKING:
    from corpus_kb.chunking.hierarchy_tree import HierarchyTree
    from corpus_kb.storage.duckdb_gateway import DuckDbGateway

# Insert order: parents, then chunks, then children, so the
# self-referencing parent_id FK always resolves.
_WRITE_LEVELS = (LEVEL_PARENT, LEVEL_CHUNK, LEVEL_CHILD)

# After a level's Arrow insert, one SELECT resolves the engine-generated
# shadow ids through the metadata `key`.
_RESOLVE_KEYS_SQL = (
    "SELECT shadow_chunk_id, json_extract_string(metadata, '$.key') AS node_key"
    " FROM shadow_chunks WHERE tenant_id = $1 AND doc_id = $2 AND level = $3"
)

_SHADOW_UPSERT_CONFLICT_SQL = (
    "ON CONFLICT (shadow_chunk_id) DO UPDATE SET"
    " embedding = excluded.embedding,"
    " embedding_model = excluded.embedding_model,"
    " dimensions = excluded.dimensions, embedded_at = NOW()"
)


async def store_tree_duckdb(
    gateway: DuckDbGateway,
    tenant_id: str,
    tree: HierarchyTree,
    parents_first: list[Any],
    vectors_1024: dict[str, list[float]] | None,
    embedding_model: str,
    metadata_by_key: dict[str, dict[str, object]] | None,
) -> tuple[int, int]:
    """One Arrow INSERT per level plus one id lookup per level; the count.

    Rows are deleted upstream; this lane inserts the rebuilt tree in one
    scope and returns (chunk_count, vector_count).
    """
    key_to_id: dict[str, str] = {}
    chunk_count = 0
    async with gateway.transaction(tenant_id) as tx:
        for level in _WRITE_LEVELS:
            nodes = [node for node in parents_first if node.level == level]
            if not nodes:
                continue
            rows = [
                {
                    "tenant_id": tenant_id,
                    "doc_id": tree.doc_id,
                    "level": node.level,
                    "seq": node.seq,
                    "parent_id": key_to_id.get(node.parent_key),
                    "text": node.text,
                    "token_count": node.token_count,
                    "start_char": node.start_char,
                    "end_char": node.end_char,
                    "boundary": node.boundary,
                    "path": tree.path,
                    "metadata": json.dumps(
                        {
                            "key": node.key,
                            "child_keys": list(node.child_keys),
                            **(metadata_by_key or {}).get(node.key, {}),
                        }
                    ),
                }
                for node in nodes
            ]
            await tx.arrow_insert("shadow_chunks", rows, casts={"metadata": "JSON"})
            key_rows = await tx.fetch(_RESOLVE_KEYS_SQL, tenant_id, tree.doc_id, level)
            for row in key_rows:
                key_to_id[str(row["node_key"])] = str(row["shadow_chunk_id"])
            chunk_count += len(nodes)
        vector_rows = [
            {
                "shadow_chunk_id": key_to_id[key],
                "tenant_id": tenant_id,
                "embedding": vector,
                "embedding_model": embedding_model,
                "dimensions": len(vector),
            }
            for key, vector in (vectors_1024 or {}).items()
            if key in key_to_id
        ]
        await tx.arrow_insert(
            "shadow_vectors",
            vector_rows,
            vector_columns={"embedding": RESEARCH_EMBEDDING_DIMENSIONS},
            conflict_sql=_SHADOW_UPSERT_CONFLICT_SQL,
        )
        vector_count = len(vector_rows)
    return chunk_count, vector_count
