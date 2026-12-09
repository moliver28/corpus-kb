"""The degraded route swap and the run-hint params (degraded W4-4/W4-5).

The swap pins which vector-dependent methods substitute to which
working lexical sibling when the embed class is dead at route time
(the router's degraded flag). The run hint carries the op's required
args (question-filled for query-shaped params, ``<name>`` placeholders
otherwise) plus the method's pinned keyphrase variant, so the plugin's
``op_runner.validate`` accepts the call. Pure reshapes: register and
catalogue lookups only — no embedder, no LLM, no config.
"""

from __future__ import annotations

from corpus_kb.analysis.method_register import MethodRecord, MethodRegister

__all__ = ["effective_record", "run_hint"]

# Degraded-aware routing (degraded program W4-4): when the embed class
# is dead at route time, the hint swaps the vector-dependent method for
# its working lexical sibling. The names are verified in
# config/analysis_methods.yaml (05 "TF-IDF keyphrase scan", 15
# "TF-IDF with logistic regression or linear SVM").
_EMBED_SUBSTITUTES: dict[str, str] = {"06": "05", "16": "15"}
_SWAP_WHY = "The embedding service is down, so the route uses {name} instead."

# The run hint's op params (degraded program W4-5): the op's required
# args ride with the question as the value; the keyphrase variants
# beyond the default pin their variant. The pin keys on (method, op),
# so a register row with another op never picks it up (the catalogue
# row orders the three variants against methods 05/06/07 —
# contracts/catalogue_analysis.py, keyphrases_extract).
_METHOD_PARAMS: dict[tuple[str, str], dict[str, object]] = {
    ("06", "keyphrases_extract"): {"variant": "embedding"},
    ("07", "keyphrases_extract"): {"variant": "llm"},
}
_QUERY_PARAMS: frozenset[str] = frozenset({"query"})


def _operation(op: str | None) -> object | None:
    """The catalogue row for this op, or ``None`` when unknown."""
    if op is None:
        return None
    from corpus_kb.contracts import OPERATIONS

    return next((entry for entry in OPERATIONS if entry.name == op), None)


def _hint_params(record: MethodRecord, question: str) -> dict[str, object]:
    """The run hint's params: the op's required args, from the register row.

    Every required catalogue param rides, with the question as the value
    for the query-shaped ones, so ``op_runner.validate`` accepts the call.
    The method's pinned variant rides for the keyphrase methods.
    """
    operation = _operation(record.op)
    params: dict[str, object] = dict(_METHOD_PARAMS.get((record.id, record.op or ""), {}))
    if operation is None:
        return params
    for spec in getattr(operation, "params", ()):
        if getattr(spec, "required", False):
            name = getattr(spec, "name", "")
            # The question fills the query-shaped args; the rest ride a
            # visible <name> placeholder the analyst replaces.
            params[name] = question if name in _QUERY_PARAMS else f"<{name}>"
    return params


def run_hint(record: MethodRecord, question: str) -> dict[str, object]:
    """The run hint: the op and its params, derived from the register row."""
    return {"op": record.op, "params": _hint_params(record, question)}


def effective_record(
    register: MethodRegister, record: MethodRecord, degraded: bool
) -> tuple[MethodRecord, bool]:
    """The record whose hint rides, plus whether the swap fired.

    The swap fires only when the router ran degraded (the embed class
    was dead at route time) and the register holds the sibling row.
    """
    if not degraded:
        return record, False
    target_id = _EMBED_SUBSTITUTES.get(record.id)
    if target_id is None:
        return record, False
    sibling = next((row for row in register.methods if row.id == target_id), None)
    if sibling is None:
        return record, False
    return sibling, True
