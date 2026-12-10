"""Precision estimator tests (docs/research/seeded-errors.md is the authority).

The Wilson intervals are computed by hand here — the reference helper
below reimplements the doc's formula, and the worked example pins the
doc's section-6 numbers. No test reads the estimator's private helpers
for its expectations.
"""

from __future__ import annotations

import math
from pathlib import Path
from statistics import NormalDist

import pytest

from corpus_kb.coding.seeded_ledger import LedgerRow
from corpus_kb.coding.seeded_precision import (
    DROP_RATE_CEILING,
    PanelDecision,
    estimate_run_report,
    load_defaults,
    wilson,
)
from corpus_kb.errors import ValidationError

Z = NormalDist().inv_cdf(0.975)

TYPE_A = "SE-TXT-01"


def _wilson_ref(p_hat: float, n: int) -> tuple[float, float]:
    """The doc's Wilson formula, written out independently."""
    denom = 1.0 + Z * Z / n
    center = (p_hat + Z * Z / (2.0 * n)) / denom
    half = Z * math.sqrt(p_hat * (1.0 - p_hat) / n + Z * Z / (4.0 * n * n)) / denom
    return (center - half, center + half)


def _defaults() -> object:
    return load_defaults()


def _ledger(rows: list[tuple[str, bool]]) -> list[LedgerRow]:
    return [
        LedgerRow(unit_id=unit_id, error_type=TYPE_A, before="b", after="a", accepted=ok)
        for unit_id, ok in rows
    ]


def _outcome(unit_id: str, a: bool, b: bool, da: str | None, db: str | None) -> PanelDecision:
    return PanelDecision(
        unit_id=unit_id, run_a_accepted=a, run_b_accepted=b, run_a_decision=da, run_b_decision=db
    )


def _worked_ledger() -> list[LedgerRow]:
    """The doc's section-6 panel: 270 planted units of one measured type."""
    return _ledger([(f"u{i}", True) for i in range(270)])


def _worked_outcomes() -> list[PanelDecision]:
    """Run A: 243/270 accepted. Run B: 208 accepted, 95 of them changed.

    Layout: 95 changed-and-accepted, 113 accepted-unchanged, 35 caught
    with a Run A decision, 27 caught with no Run A decision (the units
    that carry the alpha term).
    """
    outcomes = []
    for i in range(270):
        unit_id = f"u{i}"
        if i < 95:
            outcomes.append(_outcome(unit_id, True, True, "assign", "reject"))
        elif i < 208:
            outcomes.append(_outcome(unit_id, True, True, "assign", "assign"))
        elif i < 243:
            outcomes.append(_outcome(unit_id, True, False, "assign", None))
        else:
            outcomes.append(_outcome(unit_id, False, False, None, None))
    return outcomes


WEIGHTS = {TYPE_A: 1.0}


# --- the doc's worked example ------------------------------------------------


def test_worked_example_status_and_guards() -> None:
    report = estimate_run_report(
        _worked_ledger(), _worked_outcomes(), 1443, 1640, WEIGHTS, _defaults()
    )
    assert report["status"] == "corrected"
    guards = report["guards"]
    assert guards["separation_ok"] is True
    assert guards["range_ok"] is True
    assert guards["range_violation"] is None
    pooled = report["pooled"]
    assert pooled["alpha"] == pytest.approx(243 / 270)
    assert pooled["s"] == pytest.approx(208 / 270)
    assert pooled["beta"] == pytest.approx(95 / 270)
    assert pooled["h"] == pytest.approx((208 - 95) / 270)


def test_worked_example_wilson_intervals_match_the_doc() -> None:
    report = estimate_run_report(
        _worked_ledger(), _worked_outcomes(), 1443, 1640, WEIGHTS, _defaults()
    )
    pooled = report["pooled"]
    for key, p in (
        ("alpha_interval", 243 / 270),
        ("s_interval", 208 / 270),
        ("beta_interval", 95 / 270),
    ):
        low, high = _wilson_ref(p, 270)
        assert pooled[key] == pytest.approx([low, high], abs=1e-9)
    # The doc prints (0.858, 0.930) at z = 1.96; the stdlib quantile sits
    # a hair lower, so the pins hold to three decimals.
    assert pooled["alpha_interval"] == pytest.approx([0.858, 0.930], abs=1e-3)
    assert pooled["beta_interval"] == pytest.approx([0.297, 0.410], abs=1e-3)


def test_worked_example_mixture_and_precision() -> None:
    report = estimate_run_report(
        _worked_ledger(), _worked_outcomes(), 1443, 1640, WEIGHTS, _defaults()
    )
    alpha, s = 243 / 270, 208 / 270
    a = 1443 / 1640
    rho_ref = (a - alpha) / (s - alpha)
    gap = s - alpha
    var = (
        a * (1 - a) / 1640 / (gap * gap)
        + ((a - s) / (gap * gap)) ** 2 * (alpha * (1 - alpha) / 270)
        + (-(a - alpha) / (gap * gap)) ** 2 * (s * (1 - s) / 270)
    )
    se_ref = math.sqrt(var)
    assert report["rho_hat"] == pytest.approx(rho_ref, abs=1e-12)
    assert report["rho_se"] == pytest.approx(se_ref, abs=1e-12)
    assert report["rho_interval"] == pytest.approx(
        [max(0.0, rho_ref - Z * se_ref), min(1.0, rho_ref + Z * se_ref)], abs=1e-9
    )
    beta = 95 / 270
    assert report["pi_hat"] == pytest.approx(1 - beta * rho_ref / a, abs=1e-12)
    # The doc's conservative corner interval: (about 0.806, capped at 1).
    assert report["pi_interval"][1] == 1.0
    assert report["pi_interval"][0] == pytest.approx(0.806, abs=2e-3)
    # The doc's Wald interval on rho truncates at zero below.
    assert report["rho_interval"][0] == 0.0


def test_worked_example_per_type_table_and_remainder() -> None:
    report = estimate_run_report(
        _worked_ledger(), _worked_outcomes(), 1443, 1640, WEIGHTS, _defaults()
    )
    per_type = report["per_type"]
    assert list(per_type) == sorted(per_type)
    slot = per_type[TYPE_A]
    assert slot["m"] == 270
    assert slot["pooled"] is True
    assert slot["weight"] == 1.0
    remainder = report["remainder"]
    assert remainder["accepted"] == 1443
    assert remainder["total"] == 1640
    assert remainder["rate"] == pytest.approx(1443 / 1640)
    low, high = _wilson_ref(1443 / 1640, 1640)
    assert remainder["interval"] == pytest.approx([low, high], abs=1e-9)


def test_wilson_hand_computation_matches() -> None:
    low, high = wilson(0.9, 270, Z)
    ref_low, ref_high = _wilson_ref(0.9, 270)
    assert (low, high) == pytest.approx((ref_low, ref_high), abs=1e-12)
    # The interval brackets the point estimate and stays inside [0, 1].
    assert 0.0 <= low < 0.9 < high <= 1.0


# --- weights and determinism --------------------------------------------------


def test_weights_renormalize_over_measured_types() -> None:
    type_b = "SE-TXT-02"
    ledger = _ledger([(f"u{i}", True) for i in range(60)])
    outcomes = [
        _outcome(f"u{i}", True, i % 2 == 0, "assign", "reject" if i % 2 == 0 else "assign")
        for i in range(60)
    ]
    weights = {TYPE_A: 0.5, type_b: 0.5}
    report = estimate_run_report(ledger, outcomes, 50, 100, weights, _defaults())
    # Only TYPE_A is measured: its renormalized weight is 1.0, so the
    # pooled s equals the per-type s (0.5).
    assert report["pooled"]["s"] == pytest.approx(report["per_type"][TYPE_A]["s"])
    assert report["status"] == "corrected"


def test_machinery_type_never_pools() -> None:
    qte = "SE-QTE-01"
    ledger = _ledger([(f"u{i}", True) for i in range(30)]) + [
        LedgerRow(unit_id=f"q{i}", error_type=qte, before="b", after="a", accepted=True)
        for i in range(10)
    ]
    # 8 changed-accepted, 12 accepted-unchanged, 10 caught: the gap holds.
    outcomes = [
        _outcome(
            f"u{i}", True, i < 20, "assign", "reject" if i < 8 else ("assign" if i < 20 else None)
        )
        for i in range(30)
    ]
    for i in range(10):
        outcomes.append(_outcome(f"q{i}", True, True, "assign", "reject"))
    weights = {TYPE_A: 0.9, qte: 0.0}
    report = estimate_run_report(ledger, outcomes, 90, 100, weights, _defaults())
    assert report["status"] == "corrected"
    assert report["per_type"][qte]["pooled"] is False
    assert report["per_type"][TYPE_A]["pooled"] is True
    # The pooling basis m covers the eligible type only.
    assert report["pooled"]["m"] == 30


def test_per_type_table_is_sorted() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(30)])
    outcomes = [_outcome(f"u{i}", True, True, "assign", "assign") for i in range(30)]
    report = estimate_run_report(ledger, outcomes, 90, 100, WEIGHTS, _defaults())
    assert list(report["per_type"]) == sorted(report["per_type"])
    assert list(report["panel"]["types"]) == sorted(report["panel"]["types"])


def test_unknown_ledger_type_fails_the_pack_lookup() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(30)])
    outcomes = [_outcome(f"u{i}", True, True, "assign", "assign") for i in range(30)]
    with pytest.raises(ValidationError):
        estimate_run_report(ledger, outcomes, 90, 100, {"SE-NOPE": 1.0}, _defaults())


# --- the three statuses -------------------------------------------------------


def test_floor_guard_answers_insufficient_data() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(29)])
    outcomes = [_outcome(f"u{i}", True, True, "assign", "reject") for i in range(29)]
    report = estimate_run_report(ledger, outcomes, 90, 100, WEIGHTS, _defaults())
    assert report["status"] == "insufficient_data"
    assert "pooled" not in report
    assert "rho_hat" not in report
    assert report["guards"]["panel_ok"] is False
    assert report["guards"]["panel_reasons"]


def test_drop_rate_guard_answers_insufficient_data() -> None:
    rows = [(f"u{i}", True) for i in range(290)] + [(f"d{i}", False) for i in range(33)]
    ledger = _ledger(rows)
    outcomes = [_outcome(f"u{i}", True, True, "assign", "assign") for i in range(290)]
    assert 33 / len(rows) > DROP_RATE_CEILING
    report = estimate_run_report(ledger, outcomes, 90, 100, WEIGHTS, _defaults())
    assert report["status"] == "insufficient_data"
    assert report["panel"]["drop_rate"] == pytest.approx(33 / len(rows))


def test_separation_guard_answers_uncorrected() -> None:
    # alpha 0.9, s 0.85: the gap is 0.05, under the 0.10 floor.
    ledger = _ledger([(f"u{i}", True) for i in range(100)])
    outcomes = []
    for i in range(100):
        accepted_a = i < 90
        accepted_b = i < 85
        changed = i < 10  # beta 0.10, h 0.75
        outcomes.append(
            _outcome(
                f"u{i}",
                accepted_a,
                accepted_b,
                "assign" if accepted_a else None,
                "reject" if (accepted_b and changed) else ("assign" if accepted_b else None),
            )
        )
    report = estimate_run_report(ledger, outcomes, 87, 100, WEIGHTS, _defaults())
    assert report["status"] == "uncorrected"
    assert "rho_hat" not in report
    assert "pi_hat" not in report
    assert report["pooled"]["alpha"] == pytest.approx(0.9)
    assert report["guards"]["separation_ok"] is False
    assert report["guards"]["separation_gap"] == pytest.approx(0.05)
    assert report["guards"]["range_violation"] is None


def test_range_guard_names_the_broken_side() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(30)])
    outcomes = [
        _outcome(f"u{i}", True, i < 15, "assign", "reject" if i < 15 else None) for i in range(30)
    ]
    # A = 0.99 lies above alpha = 1.0? No — above alpha needs A > 1.0;
    # alpha here is 1.0 (all accepted in Run A), so 0.99 sits inside.
    report = estimate_run_report(ledger, outcomes, 99, 100, WEIGHTS, _defaults())
    assert report["status"] == "corrected"

    # Now break the range from below: s = 1.0 and A below s.
    outcomes_b = [_outcome(f"u{i}", True, True, "assign", "assign") for i in range(30)]
    report_b = estimate_run_report(ledger, outcomes_b, 90, 100, WEIGHTS, _defaults())
    assert report_b["status"] == "uncorrected"
    assert report_b["guards"]["range_violation"] == "A below s"
    assert report_b["guards"]["range_ok"] is False


def test_orphan_outcome_fails_the_panel_guard() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(30)])
    outcomes = [_outcome(f"u{i}", True, True, "assign", "assign") for i in range(30)]
    outcomes.append(_outcome("ghost", True, True, "assign", "assign"))
    report = estimate_run_report(ledger, outcomes, 90, 100, WEIGHTS, _defaults())
    assert report["status"] == "insufficient_data"
    assert report["panel"]["orphan_outcomes"] == 1


def test_not_measured_units_stay_in_the_audit() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(40)])
    outcomes = [
        _outcome(
            f"u{i}", True, i < 20, "assign", "reject" if i < 8 else ("assign" if i < 20 else None)
        )
        for i in range(30)
    ]
    report = estimate_run_report(ledger, outcomes, 90, 100, WEIGHTS, _defaults())
    slot = report["panel"]["types"][TYPE_A]
    assert slot["measured"] == 30
    assert slot["not_measured"] == 10
    assert slot["planted"] == 40
    assert report["status"] == "corrected"


def test_dropped_units_never_enter_the_rates() -> None:
    rows = [(f"u{i}", True) for i in range(30)] + [("drop-1", False)]
    ledger = _ledger(rows)
    outcomes = [_outcome(f"u{i}", True, True, "assign", "assign") for i in range(30)]
    report = estimate_run_report(ledger, outcomes, 90, 100, WEIGHTS, _defaults())
    assert report["panel"]["dropped_total"] == 1
    assert report["panel"]["types"][TYPE_A]["measured"] == 30


def test_no_measured_data_is_insufficient() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(30)])
    report = estimate_run_report(ledger, [], 90, 100, WEIGHTS, _defaults())
    assert report["status"] == "insufficient_data"


# --- input validation ---------------------------------------------------------


def test_remainder_counts_are_validated() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(30)])
    outcomes = [_outcome(f"u{i}", True, True, "assign", "assign") for i in range(30)]
    with pytest.raises(ValidationError):
        estimate_run_report(ledger, outcomes, 90, 0, WEIGHTS, _defaults())
    with pytest.raises(ValidationError):
        estimate_run_report(ledger, outcomes, 101, 100, WEIGHTS, _defaults())


def test_repeated_outcome_unit_fails() -> None:
    ledger = _ledger([(f"u{i}", True) for i in range(30)])
    outcomes = [_outcome("u0", True, True, "assign", "assign")] * 2
    with pytest.raises(ValidationError):
        estimate_run_report(ledger, outcomes, 90, 100, WEIGHTS, _defaults())


def test_load_defaults_reads_the_packaged_pack() -> None:
    defaults = load_defaults()
    assert defaults.confidence_level == pytest.approx(0.95)
    assert defaults.per_type_floor == 30
    assert defaults.separation_floor == pytest.approx(0.10)


def test_load_defaults_rejects_bad_values(tmp_path: Path) -> None:
    bad = tmp_path / "pack.yaml"
    bad.write_text(
        "estimator_defaults:\n  confidence_level: 1.5\n  per_type_floor: 30\n"
        "  separation_floor: 0.10\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_defaults(str(bad))
    good = tmp_path / "good.yaml"
    good.write_text(
        "estimator_defaults:\n  confidence_level: 0.9\n  per_type_floor: 20\n"
        "  separation_floor: 0.05\n",
        encoding="utf-8",
    )
    defaults = load_defaults(str(good))
    assert defaults.confidence_level == pytest.approx(0.9)
    assert defaults.per_type_floor == 20
