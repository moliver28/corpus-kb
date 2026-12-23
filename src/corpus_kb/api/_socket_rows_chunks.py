"""Spec rows for the chunk-signal read socket arm (issue #361).

``signals_for_chunk`` is the drawer's stored-signal read; its arm rides
this split module so ``_socket_rows.py`` stays at its size ceiling.
``socket_ops`` merges the rows into its dispatch table at import; this
module holds no behavior.
"""

from __future__ import annotations

from corpus_kb.api._socket_specs import _Opt, _Spec

_CHUNK = "corpus_kb.tools.chunk_signal_tools"

CHUNK_SPECS: dict[str, _Spec] = {
    "signals_for_chunk": _Spec(
        _CHUNK,
        "signals_for_chunk",
        positional=(_Opt("chunk_id", "req"),),
        opts=(
            _Opt("code_id", "str"),
            _Opt("limit", "int", 100),
            _Opt("offset", "int", 0),
        ),
    ),
}
