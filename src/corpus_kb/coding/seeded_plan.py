"""Seeded-error panel planning (deterministic).

The spec is caller-owned; the engine owns every random draw. The planner
samples units without replacement from the pool and assigns one error type
per planted unit, weighted by the spec's per-type rates over the types the
unit can carry. The same spec, pack, and units always produce the same
plan, and the plan is a snapshotable value.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

from corpus_kb.coding.seeded_pack import SeededErrorPack, SeededErrorType, types_for_data_type
from corpus_kb.errors import ValidationError


@dataclass(frozen=True)
class SeededUnit:
    """One corpus unit offered to the engine; family fields stay optional.

    ``text`` is the primary field value for the turn_text,
    classification_decision, and codebook_definition families. For a
    codebook unit, ``unit_id`` is the code id and ``text`` is the row text.
    """

    unit_id: str
    text: str
    speaker_role: str | None = None
    evidence_quote: str | None = None
    context_text: str | None = None
    definition_text: str | None = None


@dataclass(frozen=True)
class SeededErrorSpec:
    """Caller-owned seeding request. Carries no RNG of its own.

    ``error_types`` maps a pack type id to that type's share of the seeded
    units. ``unit_ids`` is the sample source: the candidate pool.
    """

    data_type: str
    error_types: dict[str, float]
    sample_size: int
    rng_seed: int
    unit_ids: list[str]


@dataclass(frozen=True)
class PlannedSeed:
    """One planned planting: one unit, one error type."""

    unit_id: str
    type_id: str


@dataclass(frozen=True)
class SeededPlan:
    """A snapshotable panel plan. Same inputs produce the same plan."""

    data_type: str
    rng_seed: int
    assignments: tuple[PlannedSeed, ...]

    def snapshot(self) -> dict[str, object]:
        """A JSON-safe, deterministically ordered plan value."""
        return {
            "data_type": self.data_type,
            "rng_seed": self.rng_seed,
            "assignments": [
                {"unit_id": seed.unit_id, "type_id": seed.type_id} for seed in self.assignments
            ],
        }


def _unit_eligible(etype: SeededErrorType, unit: SeededUnit) -> bool:
    """Whether one unit can carry one type (family field must be present)."""
    if etype.family == "evidence_quote":
        return bool(unit.evidence_quote) and not (etype.id == "SE-QTE-02" and not unit.context_text)
    if etype.family == "speaker_label":
        if not unit.speaker_role:
            return False
        flipped = etype.id == "SE-SPK-01" and unit.speaker_role not in ("moderator", "participant")
        dropped = etype.id == "SE-SPK-02" and unit.speaker_role == "unknown"
        return not (flipped or dropped)
    return bool(unit.text)


def _validate_spec(spec: SeededErrorSpec, pack: SeededErrorPack) -> None:
    """Reject a spec the engine cannot honor, with one remediation line."""
    if spec.sample_size < 1:
        raise ValidationError("sample_size must be at least 1.")
    for type_id, rate in spec.error_types.items():
        if type_id not in pack.types:
            raise ValidationError(
                f"error_types lists unknown type id '{type_id}'. "
                "Use ids from the seeded_errors pack."
            )
        if rate < 0:
            raise ValidationError(f"Rate for '{type_id}' must not be negative.")
    eligible_ids = [
        t.id for t in types_for_data_type(pack, spec.data_type) if t.id in spec.error_types
    ]
    if not eligible_ids:
        raise ValidationError(
            f"No requested error type applies to data type '{spec.data_type}'. "
            "Check the pack's applies_to lists."
        )
    if not any(spec.error_types[t] > 0 for t in eligible_ids):
        raise ValidationError("Every eligible requested type has rate 0; nothing can be planted.")


def build_plan(
    spec: SeededErrorSpec, pack: SeededErrorPack, units: Sequence[SeededUnit]
) -> SeededPlan:
    """Draw the panel deterministically: sample units, then assign types.

    Raises:
        ValidationError: The spec is infeasible, ids are missing, the seeded
            share exceeds the pack's contamination ceiling, or a sampled
            unit can carry none of the requested types.
    """
    _validate_spec(spec, pack)
    units_by_id = {u.unit_id: u for u in units}
    missing = sorted(set(spec.unit_ids) - set(units_by_id))
    if missing:
        shown = ", ".join(missing[:5])
        raise ValidationError(
            f"spec.unit_ids lists {len(missing)} ids missing from units: {shown}."
        )
    pool_ids = sorted(set(spec.unit_ids))
    if spec.sample_size > len(pool_ids):
        raise ValidationError(
            f"sample_size {spec.sample_size} exceeds the {len(pool_ids)} usable pool units."
        )
    share = spec.sample_size / len(pool_ids)
    if share > pack.contamination_ceiling:
        raise ValidationError(
            f"Seeded share {share:.3f} exceeds the contamination ceiling "
            f"{pack.contamination_ceiling}. Lower sample_size or widen the pool."
        )
    rng = random.Random(spec.rng_seed)
    picked = rng.sample(pool_ids, k=spec.sample_size)
    requested_types = [
        etype for etype in types_for_data_type(pack, spec.data_type) if etype.id in spec.error_types
    ]
    assignments: list[PlannedSeed] = []
    for unit_id in picked:
        unit = units_by_id[unit_id]
        eligible = [etype for etype in requested_types if _unit_eligible(etype, unit)]
        if not eligible:
            raise ValidationError(f"Unit '{unit_id}' can carry none of the requested types.")
        weights = [spec.error_types[etype.id] for etype in eligible]
        chosen = rng.choices(eligible, weights=weights, k=1)[0]
        assignments.append(PlannedSeed(unit_id=unit_id, type_id=chosen.id))
    ordered = sorted(assignments, key=lambda s: s.unit_id)
    return SeededPlan(data_type=spec.data_type, rng_seed=spec.rng_seed, assignments=tuple(ordered))
