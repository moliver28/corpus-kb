"""Labeling-family spec rows (pure move out of _socket_rows.py, ceiling 285).

Same row shape as the parent module; ``socket_ops`` merges via
``_SPECS.update``. The async run poll (#716) pushed the parent over its
line ceiling; this family moved out to keep the split honest.
"""

from __future__ import annotations

from corpus_kb.api._socket_specs import _Opt, _Spec

_LABEL = "corpus_kb.tools.labeling_tools"
_GOLD = "corpus_kb.tools.labeling_gold_tools"

LABELING_SPECS: dict[str, _Spec] = {
    "labeling_build": _Spec(_LABEL, "labeling_build"),
    "labeling_list": _Spec(_LABEL, "labeling_list", opts=(_Opt("limit", "int", 50),)),
    "labeling_lfs": _Spec(_LABEL, "labeling_lfs", opts=(_Opt("limit", "int", 50),)),
    "labeling_gold_check": _Spec(
        _GOLD,
        "labeling_gold_check",
        opts=(_Opt("gold_file", "sdef", ""), _Opt("confidence_level", "float", 0.95)),
    ),
}
