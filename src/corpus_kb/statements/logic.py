"""Claim-logic operations over statement atoms (athena spec op 3).

Six read-only operators: conjunction, disjunction, entailment, uplevel,
negation, contradiction. Every operator returns an ENVELOPE ONLY — no
derived-claim rows are written (persistence is deferred until a named
consumer exists; every envelope says so). Unsound forms answer honest
markers instead of guesses; unknown operators fail with the typed
validation error naming the six choices.
"""

from __future__ import annotations

from typing import Any

from corpus_kb.errors import ValidationError

from . import logic_operators as ops
from . import logic_reads as reads

Row = dict[str, Any]
JudgeFn = Any  # async (premise, hypothesis) -> verdict word; raises NliError
EmbedFn = Any  # async (text) -> unit vector or None

OPERATORS: tuple[str, ...] = (
    "conjunction",
    "disjunction",
    "entailment",
    "uplevel",
    "negation",
    "contradiction",
)

_DEFERRED_NOTE = "Derived-claim rows are not written. Persistence is deferred."


async def _require_statement(
    pool: Any, tenant_id: str, statement_id: str | None, field: str
) -> Row:
    """Fetch one live statement row, or raise the typed error naming the field."""
    if not statement_id:
        raise ValidationError(
            f"The {field} input is required for this operator.",
            remediation="Pass the statement id, then retry.",
        )
    row = await reads.fetch_statement(pool, tenant_id, statement_id)
    if row is None:
        raise ValidationError(
            f"{field} is not a live statement for this tenant.",
            remediation="List the statements, then pass a live statement id.",
        )
    return row


async def build_logic(
    pool: Any,
    tenant_id: str,
    *,
    operator: str,
    statement_a_id: str | None,
    statement_b_id: str | None,
    judge: JudgeFn,
    embed_fn: EmbedFn,
    min_signals: int = 3,
) -> dict[str, object]:
    """Dispatch one operator; every result rides the shared envelope."""
    if operator not in OPERATORS:
        raise ValidationError(
            f"Unknown operator: {operator}.",
            remediation=f"Use one of: {', '.join(OPERATORS)}.",
        )
    if operator == "contradiction":
        flags = await reads.fetch_unresolved_flags(pool, tenant_id, statement_a_id)
        result = ops.contradiction(flags, statement_a_id)
        return {"status": "success", "operator": operator, "result": result, "note": _DEFERRED_NOTE}
    a = await _require_statement(pool, tenant_id, statement_a_id, "statement_a")
    if operator == "conjunction":
        b = await _require_statement(pool, tenant_id, statement_b_id, "statement_b")
        evidence = await reads.fetch_evidence_rows(pool, tenant_id)
        result = ops.conjunction(a, b, evidence)
    elif operator == "disjunction":
        b = await _require_statement(pool, tenant_id, statement_b_id, "statement_b")
        evidence = await reads.fetch_evidence_rows(pool, tenant_id)
        result = ops.disjunction(a, b, evidence)
    elif operator == "entailment":
        b = await _require_statement(pool, tenant_id, statement_b_id, "statement_b")
        result = await ops.entailment(pool, tenant_id, a, b, judge)
    elif operator == "uplevel":
        b = await _require_statement(pool, tenant_id, statement_b_id, "statement_b")
        result = await ops.uplevel(pool, tenant_id, a, b, judge, embed_fn)
    else:
        evidence = await reads.fetch_evidence_rows(pool, tenant_id)
        flags = await reads.fetch_unresolved_flags(pool, tenant_id, statement_a_id)
        result = ops.negation(a, evidence, flags, min_signals)
    return {"status": "success", "operator": operator, "result": result, "note": _DEFERRED_NOTE}
