"""The operation catalogue: the search read family (issue #182).

``search_similar``/``search_context`` complete the search family: both
HTTP routes already existed (``api/routes_search.py``), and these rows
give them the full four-surface parity the catalogue pins. The Ask
screen's Search tab resolves both through the UI manifest.
Registry-first rule: change the row first, then the surfaces, then the
gates. All strings are plain English (ASD-STE100).
"""

from __future__ import annotations

from corpus_kb.contracts.model import (
    CLI,
    DEFAULT_TENANT_ID,
    HTTP,
    MCP,
    SOCKET,
    Operation,
    ParamSpec,
    SurfaceSpec,
)

_TENANT = ParamSpec("tenant_id", default=DEFAULT_TENANT_ID)

SEARCH_READ_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="search_similar",
        family="search",
        description="Find chunks similar to one stored chunk by vector distance.",
        handler="corpus_kb.tools.search_tools:search_similar",
        params=(
            ParamSpec("chunk_id", required=True),
            ParamSpec("k", default=10),
            ParamSpec("scope"),
            _TENANT,
        ),
        # One declared key-set on every envelope: the abstain shape (status
        # "unavailable") carries reason + remedy; success carries them null.
        envelope_keys=("status", "result", "reason", "remedy"),
        surfaces=(
            SurfaceSpec(MCP, "search_similar"),
            SurfaceSpec(CLI, "search-similar"),
            SurfaceSpec(HTTP, "/api/search/similar", "POST"),
            SurfaceSpec(SOCKET, "search_similar"),
        ),
        exit_codes=(0, 1, 3),
    ),
    Operation(
        name="search_context",
        family="search",
        description="Search with the surrounding context chunks attached.",
        handler="corpus_kb.tools.search_tools:search_context",
        params=(
            ParamSpec("query", required=True),
            ParamSpec("k", default=5),
            ParamSpec("context_chunks", default=2),
            ParamSpec("scope"),
            _TENANT,
        ),
        # W8-3: the degraded key family rides the envelope (never the rows);
        # ``remedy`` stays conditional (the degraded_empty case only).
        envelope_keys=("status", "result", "degraded_excluded"),
        surfaces=(
            SurfaceSpec(MCP, "search_context"),
            SurfaceSpec(CLI, "search-context"),
            SurfaceSpec(HTTP, "/api/search/context", "POST"),
            SurfaceSpec(SOCKET, "search_context"),
        ),
        exit_codes=(0, 1, 3),
    ),
    # Degraded-mode wave 3 (G1): the vector-free lexical read pair. Both
    # ops rank stored chunk TEXT with an in-tree MinHash, so they answer
    # while the vector store is degraded. One declared key-set on every
    # envelope: reason/remedy are None on success, window_truncated is
    # True when the corpus filled the working-set window. The abstain
    # shape (status "unavailable", reason + remedy named) is declared.
    Operation(
        name="lexical_similar",
        family="search",
        description="Find chunks with similar words to one stored chunk (no vectors).",
        handler="corpus_kb.tools.lexical_similar_tools:lexical_similar",
        params=(
            ParamSpec("chunk_id", required=True),
            ParamSpec("k", default=10),
            _TENANT,
        ),
        envelope_keys=("status", "result", "reason", "remedy", "window_truncated"),
        surfaces=(
            SurfaceSpec(MCP, "lexical_similar"),
            SurfaceSpec(CLI, "lexical-similar"),
            SurfaceSpec(HTTP, "/api/search/lexical-similar", "POST"),
            SurfaceSpec(SOCKET, "lexical_similar"),
        ),
        exit_codes=(0, 1, 3),
    ),
    Operation(
        name="lexical_duplicates",
        family="search",
        description="Rank chunks by near-duplicate word overlap (no vectors).",
        handler="corpus_kb.tools.lexical_similar_tools:lexical_duplicates",
        params=(
            ParamSpec("k", default=10),
            _TENANT,
        ),
        envelope_keys=("status", "result", "reason", "remedy", "window_truncated"),
        surfaces=(
            SurfaceSpec(MCP, "lexical_duplicates"),
            SurfaceSpec(CLI, "lexical-duplicates"),
            SurfaceSpec(HTTP, "/api/search/lexical-duplicates", "POST"),
            SurfaceSpec(SOCKET, "lexical_duplicates"),
        ),
        exit_codes=(0, 1, 3),
    ),
)
