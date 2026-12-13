"""Seeded-error pack and planner tests: determinism and spec guards.

The planner must produce the same plan from the same inputs, keep the
assignments sorted, honor per-unit type eligibility, and refuse infeasible
specs with one remediation line. Pools stay wide enough to sit inside the
pack's contamination ceiling.
"""

from __future__ import annotations

import json

import pytest

from corpus_kb.coding.seeded_pack import load_pack, types_for_data_type
from corpus_kb.coding.seeded_plan import SeededErrorSpec, SeededUnit, build_plan
from corpus_kb.errors import ValidationError

_PACK = load_pack()

_TEXT_UNITS = tuple(
    SeededUnit(unit_id=f"u-x{i:02d}", text=f"We tested control {i} quarterly.") for i in range(10)
)
_ROLE_UNITS = tuple(
    SeededUnit(
        unit_id=f"u-r{i:02d}",
        text=f"We hold review {i} monthly.",
        speaker_role="participant" if i % 2 == 0 else "moderator",
    )
    for i in range(10)
)
_UNITS = _TEXT_UNITS + _ROLE_UNITS
_TEXT_POOL = [u.unit_id for u in _TEXT_UNITS]


def _spec(
    error_types: dict[str, float],
    sample_size: int,
    rng_seed: int = 7,
    data_type: str = "interview",
    pool: list[str] | None = None,
) -> SeededErrorSpec:
    return SeededErrorSpec(
        data_type=data_type,
        error_types=error_types,
        sample_size=sample_size,
        rng_seed=rng_seed,
        unit_ids=pool or [u.unit_id for u in _UNITS],
    )


def test_pack_types_cover_data_types() -> None:
    """The packaged pack carries all 12 interview types, 9 for survey."""
    interview = types_for_data_type(_PACK, "interview")
    assert interview[0].id == "SE-DEC-01"
    assert len(interview) == 12
    assert len(types_for_data_type(_PACK, "survey")) == 9
    assert _PACK.creation_retries == 2
    assert _PACK.contamination_ceiling == 0.20


def test_build_plan_is_deterministic_and_sorted() -> None:
    """Same inputs give the same plan; assignments stay sorted; snapshot round-trips."""
    spec = _spec({"SE-TXT-01": 0.6, "SE-DEC-01": 0.4}, sample_size=4)
    first = build_plan(spec, _PACK, _UNITS)
    assert build_plan(spec, _PACK, _UNITS) == first
    assert first.assignments == tuple(sorted(first.assignments, key=lambda s: s.unit_id))
    snapshot = first.snapshot()
    assignments = snapshot["assignments"]
    assert isinstance(assignments, list)
    assert len(assignments) == 4
    assert snapshot == json.loads(json.dumps(snapshot))


def test_build_plan_different_seed_draws_differently() -> None:
    """Two seeds produce different plans on this pool (deterministic check)."""
    spec_one = _spec({"SE-TXT-01": 1.0, "SE-SPK-01": 1.0}, sample_size=4, rng_seed=1)
    spec_two = _spec({"SE-TXT-01": 1.0, "SE-SPK-01": 1.0}, sample_size=4, rng_seed=2)
    assert build_plan(spec_one, _PACK, _UNITS) != build_plan(spec_two, _PACK, _UNITS)


def test_build_plan_single_rate_pins_the_type() -> None:
    """A rate of 1.0 on one type plants that type on every sampled unit."""
    spec_role_pool = SeededErrorSpec(
        data_type="interview",
        error_types={"SE-SPK-01": 1.0},
        sample_size=2,
        rng_seed=7,
        unit_ids=[u.unit_id for u in _ROLE_UNITS],
    )
    plan = build_plan(spec_role_pool, _PACK, _UNITS)
    assert [seed.type_id for seed in plan.assignments] == ["SE-SPK-01", "SE-SPK-01"]


def test_build_plan_skips_units_that_cannot_carry_the_type() -> None:
    """Units without the family field drop out of per-unit eligibility."""
    spec = _spec({"SE-SPK-01": 1.0, "SE-TXT-01": 1.0}, sample_size=2, pool=_TEXT_POOL)
    plan = build_plan(spec, _PACK, _UNITS)
    assert [seed.type_id for seed in plan.assignments] == ["SE-TXT-01", "SE-TXT-01"]


def test_build_plan_refuses_unit_with_no_eligible_type() -> None:
    """A sampled unit that can carry nothing fails the plan with a name."""
    spec = _spec({"SE-SPK-01": 1.0}, sample_size=1, pool=_TEXT_POOL)
    with pytest.raises(ValidationError, match="can carry none"):
        build_plan(spec, _PACK, _UNITS)


def test_build_plan_enforces_contamination_ceiling() -> None:
    """A seeded share above the pack ceiling fails the plan."""
    spec = _spec({"SE-TXT-01": 1.0}, sample_size=3, pool=_TEXT_POOL)
    with pytest.raises(ValidationError, match="ceiling"):
        build_plan(spec, _PACK, _UNITS)


@pytest.mark.parametrize(
    ("spec", "match"),
    [
        (_spec({"SE-TXT-01": 1.0}, sample_size=0), "sample_size"),
        (_spec({"SE-TXT-01": -1.0}, sample_size=1), "negative"),
        (_spec({"SE-NOPE": 1.0}, sample_size=1), "unknown type id"),
        (_spec({"SE-SPK-01": 1.0}, sample_size=1, data_type="nonexistent"), "applies_to"),
        (_spec({"SE-TXT-01": 1.0}, sample_size=1, pool=["u-x00", "u-ghost"]), "missing from units"),
        (_spec({"SE-TXT-01": 1.0}, sample_size=2, pool=["u-x00"]), "exceeds"),
    ],
)
def test_build_plan_rejects_infeasible_specs(spec: SeededErrorSpec, match: str) -> None:
    """Infeasible specs raise ValidationError naming the problem."""
    with pytest.raises(ValidationError, match=match):
        build_plan(spec, _PACK, _UNITS)
