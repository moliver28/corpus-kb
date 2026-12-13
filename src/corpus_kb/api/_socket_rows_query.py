"""Spec rows for the lexical query read arms (pure data, one row per op).

The ``_socket_rows`` main table is at its line ceiling, so this split
module follows the ``_socket_rows_reingest`` pattern: ``_SPECS.update``.
Rows are mechanical: one lazy tool import, one pool slot, strict
coercion per parameter (issue #238 helpers).
"""

from __future__ import annotations

from corpus_kb.api._socket_specs import _Opt, _Spec

_LEXSIM = "corpus_kb.tools.lexical_similar_tools"

QUERY_SPECS: dict[str, _Spec] = {
    "lexical_similar": _Spec(
        _LEXSIM,
        "lexical_similar",
        positional=(_Opt("chunk_id", "req"),),
        opts=(_Opt("k", "int", 10),),
    ),
    "lexical_duplicates": _Spec(_LEXSIM, "lexical_duplicates", opts=(_Opt("k", "int", 10),)),
}
