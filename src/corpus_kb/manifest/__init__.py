"""The manifest plane: operation rows driving derived surface adapters.

Latency pass Wave 3. The catalogue (``corpus_kb.contracts``) stays the
ONE source of truth for an operation's shape; the rows here add the
adapter face, and the engines (``cli_commands``, ``http_routes``,
``socket_arms``, ``bind``) derive the surfaces from them — one manifest
row drives three surfaces, and the catalogue-derived MCP registration
(``mcp_tools``) completes the four.

Search family first (7 ops, decision 4). Registry-first: importing this
package validates every row against the catalogue (unknown op, unknown
parameter), so the manifest cannot drift ahead of it.

No third-party module imports at package level; handler and framework
imports live in the call path. The cold import of this package is the
generated-surface import set, pinned by ``bench_manifest_surface_import_p50_ms``
and enforced by the ``manifest-import`` gate (poe target + CI job +
enforcement-map row).
"""

from __future__ import annotations

from corpus_kb.manifest.cli_commands import register as register_search_commands
from corpus_kb.manifest.http_routes import search_http_routes
from corpus_kb.manifest.search_rows import ROWS_BY_OP, SEARCH_ROWS
from corpus_kb.manifest.socket_arms import SEARCH_SOCKET_ARMS

__all__ = [
    "ROWS_BY_OP",
    "SEARCH_ROWS",
    "SEARCH_SOCKET_ARMS",
    "register_search_commands",
    "search_http_routes",
]


def _validate_rows() -> None:
    """Fail the import when a row names an unknown catalogue op or param."""
    from corpus_kb.contracts import OPERATIONS

    catalogue = {op.name: op for op in OPERATIONS}
    for row in SEARCH_ROWS:
        op = catalogue.get(row.op)
        if op is None:
            raise ValueError(f"Manifest row {row.op!r} has no catalogue operation")
        known = {spec.name for spec in op.params}
        unknown = {p.name for p in row.params} - known
        if unknown:
            raise ValueError(
                f"Manifest row {row.op!r} names params outside the catalogue: {sorted(unknown)}"
            )


_validate_rows()
