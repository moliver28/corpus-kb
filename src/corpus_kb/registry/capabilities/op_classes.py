"""The per-op Ollama-class annotations (degraded program W4-3).

ONE table over two registered row sets: the method register rows (the
R1 ``methods`` kind) and the catalogue operations. A method row names an
op and its ``inputs_required``; the rule:

- ``needs_vectors`` — any naming row lists ``embeddings``.
- ``ollama_class`` — ``embed`` when vectors are needed, else ``generate``
  when any naming row lists ``llm``, else ``None``.
- Ops the register does not name carry the explicit ``None`` row.

The derivation reads registered rows only; it never probes and never
re-derives at call time (the same register + catalogue answer the same
way every time). Deterministic: catalogue order, one row per op.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["OpClass", "op_annotations"]

#: Ops the register does not name; the degraded program's scope law
#: (design section 0: "query-side ops on an already-embedded corpus")
#: pins the ``query`` op's vector use, so the row is a bridge, not a
#: guess. One line per bridged op; the derivation overrides only here.
_BRIDGE: dict[str, tuple[str | None, bool]] = {
    "query": ("embed", True),
}


@dataclass(frozen=True)
class OpClass:
    """One op's Ollama-class annotation row."""

    ollama_class: str | None
    needs_vectors: bool | None


def op_annotations() -> dict[str, OpClass]:
    """Every catalogue op's annotation, in catalogue order.

    The method register names the query-side ops; they derive from the
    naming rows' ``inputs_required``. Every other catalogue op carries
    the explicit ``None`` row, so the table always answers for the whole
    catalogue.
    """
    from corpus_kb.analysis.method_register_loader import load_method_register
    from corpus_kb.contracts import OPERATIONS

    register = load_method_register({})
    op_inputs: dict[str, set[str]] = {}
    for record in register.methods:
        if record.op:
            op_inputs.setdefault(record.op, set()).update(record.inputs_required)

    table: dict[str, OpClass] = {}
    for op in OPERATIONS:
        if op.name in _BRIDGE:
            bridge_class, bridge_vectors = _BRIDGE[op.name]
            table[op.name] = OpClass(ollama_class=bridge_class, needs_vectors=bridge_vectors)
            continue
        inputs = op_inputs.get(op.name)
        if inputs is None:
            table[op.name] = OpClass(ollama_class=None, needs_vectors=None)
            continue
        needs_vectors = "embeddings" in inputs
        if needs_vectors:
            ollama_class: str | None = "embed"
        elif "llm" in inputs:
            ollama_class = "generate"
        else:
            ollama_class = None
        table[op.name] = OpClass(ollama_class=ollama_class, needs_vectors=needs_vectors)
    return table
