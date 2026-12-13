"""Model-reply parsing and gate orchestration for seeded errors.

The model reply is never trusted. :func:`parse_creation_response` decodes
one reply into a candidate, and :func:`validate_candidate` runs the echo
checks, the op-shape checks, and every named gate the type lists in the
pack. A failed check returns one reason string; the engine retries, then
drops the unit and records the drop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from corpus_kb.coding.seeded_gate_checks import (
    CreationCandidate,
    GateContext,
    check_op_shape,
    gate_span_diff_exact,
    gate_substring_before,
    run_gates,
)
from corpus_kb.coding.structured_output import decode_json

_REPLY_KEYS: Final[frozenset[str]] = frozenset(
    {"unit_id", "type_id", "field", "op", "before_span", "after_span", "after_value"}
)


@dataclass(frozen=True)
class CreationParseResult:
    """A parsed candidate, or the failure reason for a bad reply."""

    candidate: CreationCandidate | None
    failure: str


def parse_creation_response(raw: str) -> CreationParseResult:
    """Decode one model reply into a creation candidate.

    The reply must be a JSON object with exactly the output-contract keys. A
    ``{"error": ...}`` refusal, a non-JSON reply, or a wrong key set returns
    a failure reason instead of a candidate.
    """
    decoded = decode_json(raw)
    if decoded is None:
        return CreationParseResult(None, "the reply is not a JSON object")
    if "error" in decoded:
        reason = decoded.get("error")
        return CreationParseResult(None, f"the model refused: {reason}")
    keys = frozenset(decoded)
    if keys != _REPLY_KEYS:
        missing = sorted(_REPLY_KEYS - keys)
        extra = sorted(keys - _REPLY_KEYS)
        parts = []
        if missing:
            parts.append(f"missing keys {', '.join(missing)}")
        if extra:
            parts.append(f"unexpected keys {', '.join(extra)}")
        return CreationParseResult(None, "wrong key set: " + "; ".join(parts))
    for key in ("unit_id", "type_id", "field", "op", "before_span", "after_span"):
        if not isinstance(decoded[key], str):
            return CreationParseResult(None, f"key '{key}' must be a string.")
    after_value = decoded["after_value"]
    if after_value is not None and not isinstance(after_value, str):
        return CreationParseResult(None, "key 'after_value' must be a string or null.")
    candidate = CreationCandidate(
        unit_id=decoded["unit_id"],
        type_id=decoded["type_id"],
        field=decoded["field"],
        op=decoded["op"],
        before_span=decoded["before_span"],
        after_span=decoded["after_span"],
        after_value=after_value,
    )
    return CreationParseResult(candidate, "")


def validate_candidate(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """Run the echo checks, the op shape, and every named gate.

    Returns None when the creation passes, else one reason string.
    """
    if candidate.unit_id != ctx.unit_id:
        return "unit_id echo mismatch"
    if candidate.type_id != ctx.etype.id:
        return "type_id echo mismatch"
    if candidate.field != ctx.etype.family:
        return "field echo mismatch"
    if candidate.op != ctx.etype.op:
        return "op echo mismatch"
    if not ctx.field_value:
        return "the family field value is empty"
    shape = check_op_shape(ctx, candidate)
    if shape is not None:
        return shape
    if ctx.etype.op != "set_field":
        substring = gate_substring_before(ctx, candidate)
        if substring is not None:
            return f"substring_before: {substring}"
        diff = gate_span_diff_exact(ctx, candidate)
        if diff is not None:
            return f"span_diff_exact: {diff}"
    return run_gates(ctx, candidate)
