"""Seeded-error estimator math (docs/research/seeded-errors.md, section 5).

The doc is the authority; this module implements its formulas verbatim
and invents none: per-type alpha/s/beta with Wilson score intervals, the
pooled rates through the pack's mix weights, the mixture identity
``rho_hat = (A - alpha) / (s - alpha)`` with its delta-method Wald
interval, and ``pi_hat = 1 - beta * rho_hat / A`` with the doc's
conservative corner interval. The join, the guards, and the three
statuses live in :mod:`corpus_kb.coding.seeded_precision`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from statistics import NormalDist

import yaml

from corpus_kb.errors import ValidationError

#: The packaged pack file, for the doc's pinned guard constants (the
#: config directory sits beside the coding package, one level up).
PACKAGED_SEEDED_ERRORS = Path(__file__).resolve().parent.parent / "config" / "seeded_errors.yaml"


@dataclass(frozen=True)
class PanelDecision:
    """One planted unit's Run A and Run B outcome on the candidate codes."""

    unit_id: str
    run_a_accepted: bool
    run_b_accepted: bool
    run_a_decision: str | None = None
    run_b_decision: str | None = None


@dataclass(frozen=True)
class EstimatorDefaults:
    """The doc's pinned guard constants (the pack's estimator_defaults)."""

    confidence_level: float = 0.95
    per_type_floor: int = 30
    separation_floor: float = 0.10


def load_defaults(config_path: str | None = None) -> EstimatorDefaults:
    """Read the guard constants from the pack; doc pins as fallback."""
    path = Path(config_path) if config_path else PACKAGED_SEEDED_ERRORS
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    defaults = data.get("estimator_defaults", {}) if isinstance(data, dict) else {}
    if not isinstance(defaults, dict):
        raise ValidationError("estimator_defaults must be a mapping.")
    confidence = defaults.get("confidence_level", 0.95)
    floor = defaults.get("per_type_floor", 30)
    separation = defaults.get("separation_floor", 0.10)
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValidationError("confidence_level must be a number in (0, 1).")
    if not 0.0 < float(confidence) < 1.0:
        raise ValidationError("confidence_level must be a number in (0, 1).")
    if isinstance(floor, bool) or not isinstance(floor, int) or floor < 1:
        raise ValidationError("per_type_floor must be a whole number of 1 or more.")
    if isinstance(separation, bool) or not isinstance(separation, (int, float)):
        raise ValidationError("separation_floor must be a number in [0, 1].")
    if not 0.0 <= float(separation) <= 1.0:
        raise ValidationError("separation_floor must be a number in [0, 1].")
    return EstimatorDefaults(
        confidence_level=float(confidence),
        per_type_floor=int(floor),
        separation_floor=float(separation),
    )


@dataclass
class _TypeSlot:
    """One type's ledger counts and outcomes (audit-walk mutable)."""

    type_id: str
    planted: int = 0
    dropped: int = 0
    outcomes: list[PanelDecision] = field(default_factory=list)


@dataclass(frozen=True)
class _Audit:
    """The joined panel: counts per type plus the join gaps."""

    slots: dict[str, _TypeSlot]
    planted_total: int
    dropped_total: int
    orphan_outcomes: int

    @property
    def drop_rate(self) -> float:
        """Dropped creations over planted units (zero panels: zero)."""
        return self.dropped_total / self.planted_total if self.planted_total else 0.0


def z_score(confidence_level: float) -> float:
    """The two-sided normal quantile for one coverage level."""
    return NormalDist().inv_cdf((1.0 + confidence_level) / 2.0)


def wilson(p_hat: float, n: int, z: float) -> tuple[float, float]:
    """The Wilson score interval (doc 5.5), clamped to [0, 1]."""
    if n <= 0:
        raise ValidationError("A Wilson interval needs at least one observation.")
    denom = 1.0 + z * z / n
    center = (p_hat + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(p_hat * (1.0 - p_hat) / n + z * z / (4.0 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def counts(slot: _TypeSlot) -> tuple[int, int, int, int]:
    """(accepted_a, accepted_b, escaped, m); escaped = doc class rule."""
    m = len(slot.outcomes)
    accepted_a = sum(1 for o in slot.outcomes if o.run_a_accepted)
    accepted_b = sum(1 for o in slot.outcomes if o.run_b_accepted)
    escaped = sum(
        1 for o in slot.outcomes if o.run_b_accepted and o.run_a_decision != o.run_b_decision
    )
    return accepted_a, accepted_b, escaped, m


def type_rates(slot: _TypeSlot, z: float) -> dict[str, object]:
    """One type's alpha/s/beta/h with Wilson intervals over its m units."""
    accepted_a, accepted_b, escaped, m = counts(slot)
    alpha, s, beta = accepted_a / m, accepted_b / m, escaped / m
    return {
        "m": m,
        "alpha": alpha,
        "s": s,
        "beta": beta,
        "h": s - beta,
        "alpha_interval": list(wilson(alpha, m, z)),
        "s_interval": list(wilson(s, m, z)),
        "beta_interval": list(wilson(beta, m, z)),
    }


def eligible_slots(
    audit: _Audit, mix_weights: dict[str, float]
) -> list[tuple[str, _TypeSlot, float]]:
    """Measured positive-weight types, weights renormalized (doc 5.1).

    Machinery-audit types (weight 0) never pool.
    """
    slots = [(tid, s) for tid, s in sorted(audit.slots.items()) if s.outcomes]
    missing = [tid for tid, _slot in slots if tid not in mix_weights]
    if missing:
        raise ValidationError(f"Mix weights miss the ledger types: {', '.join(missing)}.")
    positive = [(tid, slot) for tid, slot in slots if mix_weights[tid] > 0]
    total = sum(mix_weights[tid] for tid, _slot in positive)
    if total <= 0:
        raise ValidationError("The measured types carry no positive mix weight.")
    return [(tid, slot, mix_weights[tid] / total) for tid, slot in positive]


def pooled_points(audit: _Audit, mix_weights: dict[str, float]) -> tuple[float, float, float, int]:
    """The pooled alpha/s/beta points and the pooling basis m (doc 5.1)."""
    alpha = s = beta = 0.0
    m = 0
    for _tid, slot, weight in eligible_slots(audit, mix_weights):
        accepted_a, accepted_b, escaped, slot_m = counts(slot)
        alpha += weight * (accepted_a / slot_m)
        s += weight * (accepted_b / slot_m)
        beta += weight * (escaped / slot_m)
        m += slot_m
    return alpha, s, beta, m


def rate_tables(
    audit: _Audit,
    mix_weights: dict[str, float],
    z: float,
    remainder_accepted: int,
    remainder_total: int,
) -> dict[str, object]:
    """The per-type Wilson table plus the pooled rates (doc 5.1, 5.5)."""
    pooled_ids = {tid for tid, _slot, _w in eligible_slots(audit, mix_weights)}
    per_type: dict[str, dict[str, object]] = {}
    for type_id, slot in sorted(audit.slots.items()):
        if not slot.outcomes:
            continue
        rates = type_rates(slot, z)
        rates["weight"] = mix_weights.get(type_id, 0.0)
        rates["pooled"] = type_id in pooled_ids
        per_type[type_id] = rates
    alpha, s, beta, m = pooled_points(audit, mix_weights)
    rate = remainder_accepted / remainder_total
    return {
        "pooled": {
            "alpha": alpha,
            "s": s,
            "beta": beta,
            "h": s - beta,
            "m": m,
            "alpha_interval": list(wilson(alpha, m, z)),
            "s_interval": list(wilson(s, m, z)),
            "beta_interval": list(wilson(beta, m, z)),
        },
        "remainder": {
            "accepted": remainder_accepted,
            "total": remainder_total,
            "rate": rate,
            "interval": list(wilson(rate, remainder_total, z)),
        },
        "per_type": per_type,
    }


def mixture_claims(
    audit: _Audit,
    mix_weights: dict[str, float],
    z: float,
    remainder_accepted: int,
    remainder_total: int,
) -> dict[str, object]:
    """rho_hat, pi_hat, and their intervals (doc 5.2, 5.3, 5.5)."""
    alpha, s, beta, m = pooled_points(audit, mix_weights)
    a = remainder_accepted / remainder_total
    rho = (a - alpha) / (s - alpha)
    gap = s - alpha
    var = (
        a * (1.0 - a) / remainder_total / (gap * gap)
        + ((a - s) / (gap * gap)) ** 2 * (alpha * (1.0 - alpha) / m)
        + (-(a - alpha) / (gap * gap)) ** 2 * (s * (1.0 - s) / m)
    )
    se = math.sqrt(var)
    rho_interval = (max(0.0, rho - z * se), min(1.0, rho + z * se))
    pi = 1.0 - beta * rho / a
    beta_lo, beta_hi = wilson(beta, m, z)
    a_lo, a_hi = wilson(a, remainder_total, z)
    pi_low = 1.0 - beta_hi * rho_interval[1] / a_hi
    pi_high = 1.0 - beta_lo * rho_interval[0] / a_lo
    return {
        "rho_hat": rho,
        "rho_se": se,
        "rho_interval": list(rho_interval),
        "pi_hat": pi,
        "pi_interval": [max(0.0, pi_low), min(1.0, pi_high)],
    }
