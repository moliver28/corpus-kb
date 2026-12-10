"""Named verification-gate checks for seeded-error creation.

Pure check functions behind the gate names in the pack. Each takes a
:class:`GateContext` (unit-side values only) and one parsed candidate, and
returns a reason string on failure or None on pass. The registry maps the
pack's gate names to these functions.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from corpus_kb.coding.quote_verification import (
    classify_quote,
    normalize_quote,
    normalize_with_map,
)
from corpus_kb.coding.seeded_pack import VALID_ROLES, SeededErrorType

GateFn = Callable[["GateContext", "CreationCandidate"], str | None]


@dataclass(frozen=True)
class GateContext:
    """The unit-side values the gates read. Nothing here is model output."""

    etype: SeededErrorType
    unit_id: str
    unit_text: str
    field_value: str
    context_text: str
    speaker_role: str | None


@dataclass(frozen=True)
class CreationCandidate:
    """One parsed model reply for a creation call."""

    unit_id: str
    type_id: str
    field: str
    op: str
    before_span: str
    after_span: str
    after_value: str | None


def count_occurrences(haystack: str, needle: str) -> int:
    """Count occurrences of needle in haystack, possibly overlapping."""
    if not needle:
        return 0
    count = 0
    start = 0
    while True:
        index = haystack.find(needle, start)
        if index == -1:
            return count
        count += 1
        start = index + 1


def normalized_span_count(text: str, quote: str) -> int:
    """Distinct boundary-aligned spans of quote in text.

    Mirrors the ambiguity rule of quote_verification.classify_quote on the
    shared NFC-normalized form: whitespace-variant or composed/decomposed
    copies count when they sit at distinct spans.
    """
    normalized_quote = normalize_quote(quote)
    if not normalized_quote:
        return 0
    normalized_text, bounds = normalize_with_map(text)
    spans: set[tuple[int, int]] = set()
    start = 0
    while True:
        position = normalized_text.find(normalized_quote, start)
        if position == -1:
            break
        start = position + 1
        end_position = position + len(normalized_quote)
        start_is_boundary = position == 0 or bounds[position] != bounds[position - 1]
        end_is_boundary = (
            end_position == len(bounds) - 1 or bounds[end_position] != bounds[end_position - 1]
        )
        if start_is_boundary and end_is_boundary:
            spans.add((bounds[position], bounds[end_position]))
    return len(spans)


def gate_span_diff_exact(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """The one-span replacement must change the text."""
    rebuilt = ctx.field_value.replace(candidate.before_span, candidate.after_span, 1)
    if rebuilt == ctx.field_value:
        return "the one-span replacement does not change the text"
    return None


def gate_substring_before(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """before_span occurs exactly once, raw and after the shared NFC pass."""
    raw_count = count_occurrences(ctx.field_value, candidate.before_span)
    if raw_count != 1:
        return f"before_span occurs {raw_count} times in the field value (want exactly 1)"
    normalized_field, _ = normalize_with_map(ctx.field_value)
    normalized_count = count_occurrences(normalized_field, normalize_quote(candidate.before_span))
    if normalized_count != 1:
        return f"before_span occurs {normalized_count} times after NFC (want exactly 1)"
    return None


def gate_nonempty_after(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """after_span is non-empty unless the op deletes the span."""
    if ctx.etype.op == "delete_span":
        if candidate.after_span != "":
            return "after_span must be empty for a delete_span"
        return None
    if not candidate.after_span:
        return "after_span is empty"
    return None


def gate_quote_not_found(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """The planted quote must fail classify_quote against the unit text."""
    status, _ = classify_quote(candidate.after_span, ctx.unit_text)
    if status != "not_found":
        return f"the planted quote verifies against the unit text ({status})"
    return None


def gate_quote_only_in_context(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """The planted quote sits in the context text, never the unit text."""
    if not ctx.context_text:
        return "the unit has no preceding context text"
    if candidate.after_span not in ctx.context_text:
        return "the planted quote does not occur in the context text"
    return gate_quote_not_found(ctx, candidate)


def gate_ambiguous_span_count(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """The planted quote matches two or more normalized spans."""
    count = normalized_span_count(ctx.unit_text, candidate.after_span)
    if count < 2:
        return f"the planted quote matches {count} normalized span(s) (want 2 or more)"
    return None


def gate_role_value_change(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """The speaker role changed to a valid different value."""
    role = candidate.after_value
    if role is None:
        return "after_value is null for a set_field operation"
    if role not in VALID_ROLES:
        return f"after_value '{role}' is not a valid speaker role"
    if ctx.speaker_role is None:
        return "the unit has no stored speaker role"
    if role == ctx.speaker_role:
        return "after_value equals the stored speaker role"
    if ctx.etype.id == "SE-SPK-01" and role not in ("moderator", "participant"):
        return "role_flip needs moderator or participant"
    if ctx.etype.id == "SE-SPK-02" and role != "unknown":
        return "role_drop needs the unknown role"
    return None


def gate_registry_row_diff(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """Only the targeted row text changed, through one span replacement.

    The engine records the before-row digest on acceptance, so a fork build
    can prove the row history.
    """
    parts = ctx.field_value.split(candidate.before_span)
    if len(parts) != 2:
        return "before_span does not split the row text at exactly one site"
    rebuilt = parts[0] + candidate.after_span + parts[1]
    expected = ctx.field_value.replace(candidate.before_span, candidate.after_span, 1)
    if rebuilt != expected:
        return "the rebuilt row text is inconsistent with a single replacement"
    return None


_GATES: Final[dict[str, GateFn]] = {
    "span_diff_exact": gate_span_diff_exact,
    "substring_before": gate_substring_before,
    "nonempty_after": gate_nonempty_after,
    "quote_not_found": gate_quote_not_found,
    "quote_only_in_context": gate_quote_only_in_context,
    "ambiguous_span_count": gate_ambiguous_span_count,
    "role_value_change": gate_role_value_change,
    "registry_row_diff": gate_registry_row_diff,
}


def check_op_shape(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """Per-type shape check: the span pair must fit the type's op."""
    op = ctx.etype.op
    if op == "set_field":
        return None
    if not candidate.before_span:
        return "before_span is empty"
    if op == "delete_span" and candidate.after_span != "":
        return "after_span must be empty for a delete_span"
    if op == "replace_span" and not candidate.after_span:
        return "after_span is empty for a replace_span"
    if op == "insert_span":
        if candidate.after_span == candidate.before_span:
            return "after_span equals before_span; nothing is inserted"
        if candidate.before_span not in candidate.after_span:
            return "after_span must contain before_span for an insert_span"
    return None


def run_gates(ctx: GateContext, candidate: CreationCandidate) -> str | None:
    """Run every named gate the type lists, in pack order."""
    for name in ctx.etype.verification:
        gate = _GATES[name]
        reason = gate(ctx, candidate)
        if reason is not None:
            return f"{name}: {reason}"
    return None
