"""Manifest-derived socket arms for the search family (Wave 3).

The three domain-command arms (``search``, ``query``, ``verify_answer``)
derive from the manifest rows through the shared engine (``bind``), so
the socket surface stays key-set identical with HTTP by construction —
the same wraps, spans, and coercions the derived routes run. The four
mechanical arms (search_similar, search_context, the lexical pair) were
already spec rows in ``api._socket_rows`` / ``_socket_rows_query`` and
stay there.

The replaced hand arms (``api._socket_arms``) declared no telemetry
event for these three ops (issue #442's no-event paths); the derived
arms keep that contract. Lazy imports inside the arm bodies match the
hand arms, so monkeypatched handler singletons behave identically.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from corpus_kb.manifest.bind import run_domain
from corpus_kb.manifest.model import OpRow
from corpus_kb.manifest.search_rows import DOMAIN_ROWS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    Arm = Callable[[dict[str, Any], str], Awaitable[dict[str, Any]]]

# Ops whose socket surface already rides the mechanical spec rows
# (``api._socket_rows`` / ``_socket_rows_query``); their arms stay there.
_SOCKET_COVERED: frozenset[str] = frozenset(
    {"search_similar", "search_context", "lexical_similar", "lexical_duplicates"}
)


def _domain_arm(row: OpRow) -> Arm:
    """One socket arm: dispatch params through the shared domain engine."""

    async def arm(params: dict[str, Any], tenant_id: str) -> dict[str, Any]:
        return await run_domain(row, params, tenant_id)

    arm.__name__ = f"manifest_{row.op}"
    arm.__doc__ = f"Socket arm for {row.op} (manifest row): derived search-family arm."
    return arm


SEARCH_SOCKET_ARMS: dict[str, Arm] = {
    row.op: _domain_arm(row) for row in DOMAIN_ROWS if row.op not in _SOCKET_COVERED
}
