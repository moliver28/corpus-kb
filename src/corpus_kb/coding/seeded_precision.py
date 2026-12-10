"""Seeded-error precision estimator (docs/research/seeded-errors.md, section 5).

This module owns the join and the guards; the formulas live in
:mod:`corpus_kb.coding.seeded_math`. The doc is the authority for both.
The estimator reports one of three statuses behind the pinned guards:

  * ``corrected`` — all guards pass: the rates, ``rho_hat``, ``pi_hat``,
    and their intervals;
  * ``uncorrected`` — a separation or range guard fails after enough
    data: the rates without any mixture claim;
  * ``insufficient_data`` — a panel guard fails: the panel audit only.

No point estimate leaves this module when a guard fails.
"""

from __future__ import annotations

from corpus_kb.coding.seeded_ledger import LedgerRow
from corpus_kb.coding.seeded_math import (
    EstimatorDefaults,
    PanelDecision,
    _Audit,
    _TypeSlot,
    load_defaults,
    mixture_claims,
    rate_tables,
    wilson,
    z_score,
)
from corpus_kb.errors import ValidationError

#: The doc's panel guard: the creation drop rate stays at or below 10
#: percent (doc, Guards; the share lives in the doc text, not the YAML).
DROP_RATE_CEILING = 0.10

__all__ = [
    "DROP_RATE_CEILING",
    "EstimatorDefaults",
    "PanelDecision",
    "estimate_run_report",
    "load_defaults",
    "wilson",
]


def estimate_run_report(
    ledger: list[LedgerRow],
    outcomes: list[PanelDecision],
    remainder_accepted: int,
    remainder_total: int,
    mix_weights: dict[str, float],
    defaults: EstimatorDefaults,
) -> dict[str, object]:
    """Join the ledger with the run outcomes and return the doc's run report.

    The report follows the doc (Artifacts): the panel audit, the per-type
    rate table with Wilson intervals, the pooled rates, the remainder
    accept rate A, and — behind the guards — the mixture and precision
    claims. ``insufficient_data`` reports the audit only; ``uncorrected``
    reports the rates without the mixture claims.
    """
    if remainder_total < 1:
        raise ValidationError("The estimator needs the remainder_total count.")
    if remainder_accepted < 0 or remainder_accepted > remainder_total:
        raise ValidationError("remainder_accepted must lie in [0, remainder_total].")
    audit = _audit(ledger, outcomes)
    guards = _guards(audit, mix_weights, defaults)
    report: dict[str, object] = {
        "status": "insufficient_data",
        "panel": _panel_block(audit),
        "guards": guards,
    }
    if not guards["panel_ok"]:
        return report
    z = z_score(defaults.confidence_level)
    report["status"] = "uncorrected"
    report.update(rate_tables(audit, mix_weights, z, remainder_accepted, remainder_total))
    pooled = report["pooled"]
    assert isinstance(pooled, dict)
    alpha = float(pooled["alpha"])
    s = float(pooled["s"])
    gap = alpha - s
    violation = _range_violation(alpha, s, remainder_accepted, remainder_total)
    guards["separation_gap"] = gap
    guards["separation_ok"] = gap >= defaults.separation_floor
    guards["range_violation"] = violation
    guards["range_ok"] = violation is None
    if gap < defaults.separation_floor or violation is not None:
        return report
    report["status"] = "corrected"
    report.update(mixture_claims(audit, mix_weights, z, remainder_accepted, remainder_total))
    return report


def _audit(ledger: list[LedgerRow], outcomes: list[PanelDecision]) -> _Audit:
    """Join ledger rows with outcomes; one measured outcome per unit."""
    measured = {outcome.unit_id: outcome for outcome in outcomes}
    if len(measured) != len(outcomes):
        raise ValidationError("The run outcomes repeat a unit_id.")
    by_unit = {row.unit_id: row for row in ledger}
    if len(by_unit) != len(ledger):
        raise ValidationError("The seeded ledger repeats a unit_id.")
    slots: dict[str, _TypeSlot] = {}
    for row in ledger:
        slot = slots.setdefault(row.error_type, _TypeSlot(type_id=row.error_type))
        slot.planted += 1
        if not row.accepted:
            slot.dropped += 1
    orphans = 0
    for unit_id, outcome in measured.items():
        row = by_unit.get(unit_id)
        if row is None:
            orphans += 1
        else:
            slots[row.error_type].outcomes.append(outcome)
    return _Audit(
        slots=slots,
        planted_total=len(ledger),
        dropped_total=sum(1 for row in ledger if not row.accepted),
        orphan_outcomes=orphans,
    )


def _range_violation(alpha: float, s: float, accepted: int, total: int) -> str | None:
    """The doc's range guard: A lies in [s, alpha]; name the broken side."""
    rate = accepted / total
    if rate < s:
        return "A below s"
    if rate > alpha:
        return "A above alpha"
    return None


def _panel_block(audit: _Audit) -> dict[str, object]:
    """The panel audit: per-type counts, drops, and the join gaps."""
    return {
        "planted_total": audit.planted_total,
        "dropped_total": audit.dropped_total,
        "drop_rate": audit.drop_rate,
        "orphan_outcomes": audit.orphan_outcomes,
        "types": {
            type_id: {
                "planted": slot.planted,
                "dropped": slot.dropped,
                "measured": len(slot.outcomes),
                "not_measured": slot.planted - slot.dropped - len(slot.outcomes),
            }
            for type_id, slot in sorted(audit.slots.items())
        },
    }


def _guards(
    audit: _Audit, mix_weights: dict[str, float], defaults: EstimatorDefaults
) -> dict[str, object]:
    """The doc's panel guard, with plain-English reasons for each failure.

    The floor applies to estimator-eligible types only: machinery-audit
    types carry mix weight 0, and the doc allows their small counts
    (doc, Contamination-rate guidance).
    """
    reasons: list[str] = []
    for type_id, slot in sorted(audit.slots.items()):
        if slot.outcomes and type_id not in mix_weights:
            raise ValidationError(f"Mix weights miss the ledger type: {type_id}.")
        weight = mix_weights.get(type_id, 0.0)
        if slot.outcomes and weight > 0 and len(slot.outcomes) < defaults.per_type_floor:
            reasons.append(
                f"{type_id} measured {len(slot.outcomes)} units, "
                f"the floor is {defaults.per_type_floor}."
            )
    if audit.drop_rate > DROP_RATE_CEILING:
        reasons.append(f"drop rate {audit.drop_rate:.2f} is above {DROP_RATE_CEILING:.2f}.")
    if audit.orphan_outcomes:
        reasons.append(f"{audit.orphan_outcomes} run outcomes name no planted unit.")
    if not any(slot.outcomes for slot in audit.slots.values()):
        reasons.append("no panel unit carries a run outcome.")
    elif not any(
        slot.outcomes and mix_weights.get(tid, 0.0) > 0 for tid, slot in audit.slots.items()
    ):
        reasons.append("no estimator-eligible type carries a measured outcome.")
    return {
        "panel_ok": not reasons,
        "panel_reasons": reasons,
        "separation_ok": None,
        "range_ok": None,
        "separation_gap": None,
        "range_violation": None,
    }
