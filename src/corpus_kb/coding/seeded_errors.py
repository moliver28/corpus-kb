"""Seeded-error engine: create, verify, and ledger one error per unit.

``apply_spec`` plans the panel (``seeded_plan.build_plan``), composes each
creation prompt, calls the coder client through an injected callable, and
verifies every reply with harness-side gates. Only verified contaminations
enter the ledger. A failed creation retries at most ``creation_retries``
times, then the unit drops and the drop is recorded honestly. The plan and
the ledger reader are re-exported here; the estimator lane builds on both.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from corpus_kb.coding.seeded_gate_checks import CreationCandidate, GateContext
from corpus_kb.coding.seeded_gates import parse_creation_response, validate_candidate
from corpus_kb.coding.seeded_ledger import LEDGER_FILENAME, LedgerRow, load_ledger, write_ledger
from corpus_kb.coding.seeded_pack import SeededErrorPack, SeededErrorType, load_pack
from corpus_kb.coding.seeded_plan import (
    PlannedSeed,
    SeededErrorSpec,
    SeededPlan,
    SeededUnit,
    build_plan,
)
from corpus_kb.coding.seeded_prompt import build_creation_prompt

__all__ = [
    "LEDGER_FILENAME",
    "AppliedSeed",
    "ApplyResult",
    "DroppedSeed",
    "LedgerRow",
    "LlmCall",
    "PlannedSeed",
    "SeededErrorSpec",
    "SeededPlan",
    "SeededUnit",
    "apply_spec",
    "build_plan",
    "load_ledger",
]

LlmCall = Callable[[str], Awaitable[str]]


@dataclass(frozen=True)
class AppliedSeed:
    """One accepted planting, with digests for the run manifest."""

    unit_id: str
    type_id: str
    before: str
    after: str
    before_digest: str
    after_digest: str


@dataclass(frozen=True)
class DroppedSeed:
    """One planting that failed every attempt. Recorded, never fabricated."""

    unit_id: str
    type_id: str
    reason: str
    attempts: int


@dataclass(frozen=True)
class ApplyResult:
    """The outcome of one seeding run over one plan."""

    plan: SeededPlan
    accepted: tuple[AppliedSeed, ...]
    dropped: tuple[DroppedSeed, ...]
    ledger_path: Path


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _field_value(etype: SeededErrorType, unit: SeededUnit) -> str:
    if etype.family == "evidence_quote":
        return unit.evidence_quote or ""
    if etype.family == "speaker_label":
        return unit.speaker_role or ""
    return unit.text


def _contaminated_value(
    etype: SeededErrorType, field_value: str, candidate: CreationCandidate
) -> str:
    """Rebuild the edited field value from verified spans (or the role)."""
    if etype.family == "speaker_label":
        return candidate.after_value or ""
    return field_value.replace(candidate.before_span, candidate.after_span, 1)


async def apply_spec(
    spec: SeededErrorSpec,
    units: Sequence[SeededUnit],
    llm_call: LlmCall,
    run_dir: Path,
    pack: SeededErrorPack | None = None,
) -> ApplyResult:
    """Seed the panel: plan, create, verify, and write the ledger.

    Args:
        spec: The caller-owned seeding request.
        units: The corpus units the spec's pool draws from.
        llm_call: Async callable taking the prompt text, returning the raw
            model reply. Wrap ``coding.coder_client.call_ollama`` here.
        run_dir: Run directory that receives the sidecar ledger.
        pack: Optional pack override; defaults to the packaged pack.

    Returns:
        The plan, the accepted seeds, the honest drops, and the ledger path.
    """
    resolved_pack = pack or load_pack()
    plan = build_plan(spec, resolved_pack, units)
    units_by_id = {u.unit_id: u for u in units}
    accepted: list[AppliedSeed] = []
    dropped: list[DroppedSeed] = []
    rows: list[LedgerRow] = []
    for seed in plan.assignments:
        etype = resolved_pack.types[seed.type_id]
        unit = units_by_id[seed.unit_id]
        field_value = _field_value(etype, unit)
        prompt = build_creation_prompt(
            resolved_pack,
            etype,
            unit.unit_id,
            unit.text,
            speaker_role=unit.speaker_role,
            evidence_quote=unit.evidence_quote,
            context_text=unit.context_text,
            definition_text=unit.definition_text,
        )
        attempts = 1 + resolved_pack.creation_retries
        failure = "no attempt was made"
        outcome: AppliedSeed | None = None
        for _ in range(attempts):
            raw = await llm_call(prompt)
            parsed = parse_creation_response(raw)
            if parsed.candidate is None:
                failure = parsed.failure
                continue
            ctx = GateContext(
                etype=etype,
                unit_id=unit.unit_id,
                unit_text=unit.text,
                field_value=field_value,
                context_text=unit.context_text or "",
                speaker_role=unit.speaker_role,
            )
            gate_failure = validate_candidate(ctx, parsed.candidate)
            if gate_failure is not None:
                failure = gate_failure
                continue
            after = _contaminated_value(etype, field_value, parsed.candidate)
            outcome = AppliedSeed(
                unit_id=unit.unit_id,
                type_id=etype.id,
                before=field_value,
                after=after,
                before_digest=_sha256(field_value),
                after_digest=_sha256(after),
            )
            break
        if outcome is not None:
            accepted.append(outcome)
            rows.append(
                LedgerRow(
                    unit_id=outcome.unit_id,
                    error_type=outcome.type_id,
                    before=outcome.before,
                    after=outcome.after,
                    accepted=True,
                )
            )
        else:
            dropped.append(
                DroppedSeed(
                    unit_id=unit.unit_id, type_id=etype.id, reason=failure, attempts=attempts
                )
            )
            rows.append(
                LedgerRow(
                    unit_id=unit.unit_id,
                    error_type=etype.id,
                    before=field_value,
                    after=None,
                    accepted=False,
                )
            )
    ledger_path = run_dir / LEDGER_FILENAME
    write_ledger(ledger_path, rows)
    return ApplyResult(
        plan=plan, accepted=tuple(accepted), dropped=tuple(dropped), ledger_path=ledger_path
    )
