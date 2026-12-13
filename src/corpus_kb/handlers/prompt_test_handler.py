"""Prompt-test handler — render one prompt template, run the coder, summarize.

Renders a template (or the default coder window) over sampled corpus units,
calls the coder model, and answers a decisions summary without store writes.
Optional blocks reuse the one implementation: ``reliability_alpha`` (through
``CodingHandler.handle_reliability``) and ``seeded_errors`` (in
``prompt_test_seeded``)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from corpus_kb.coding._scope import CodingStore, tenant_scope
from corpus_kb.coding.coder_client import call_ollama
from corpus_kb.coding.coder_window import MAX_CANDIDATE_CODES, build_window, parse_decisions
from corpus_kb.coding.prompt_templates import parse_prompt_template
from corpus_kb.errors import ValidationError
from corpus_kb.handlers import prompt_test_seeded

#: The window call: one prompt in, one parsed coder reply out.
CallFn = Callable[[str], Awaitable[dict[str, Any]]]

#: Guard against an accidental whole-corpus sweep through one call.
SAMPLE_N_CEILING = 100

_CODE_FIELDS = ("brief_definition", "inclusion_criteria", "exclusion_criteria")


@dataclass
class _CodeTally:
    """One candidate code's decision counts (the summary's accumulator)."""

    assign: int = 0
    reject: int = 0
    confidence_sum: float = 0.0
    confidence_n: int = 0


async def read_units(
    pool: CodingStore,
    tenant_id: UUID,
    unit_ids: list[str] | None,
    sample_n: int,
) -> list[dict[str, Any]]:
    """Read the sample units in a deterministic order (chunk id ascending)."""
    async with tenant_scope(pool, tenant_id) as conn:
        if unit_ids:
            rows = await conn.fetch(
                "SELECT chunk_id, text FROM chunks WHERE tenant_id=$1"
                " AND chunk_id = ANY($2::uuid[]) ORDER BY chunk_id",
                tenant_id,
                [str(u) for u in unit_ids],
            )
        else:
            rows = await conn.fetch(
                "SELECT chunk_id, text FROM chunks WHERE tenant_id=$1 ORDER BY chunk_id LIMIT $2",
                tenant_id,
                sample_n,
            )
    return [dict(row) for row in rows]


class PromptTestHandler:
    """The prompt-test pipeline: window, model call, summary, optional blocks."""

    def __init__(
        self,
        pool: CodingStore,
        model: str = "qwen3:8b",
        base_url: str = "http://localhost:11434",
    ) -> None:
        """Take one store: an asyncpg pool or a SqlGateway (the coding seam)."""
        self._pool = pool
        self._model = model
        self._base_url = base_url

    async def handle_prompt_test(
        self,
        tenant_id: UUID,
        codes: list[dict[str, Any]],
        template: str | None = None,
        unit_ids: list[str] | None = None,
        sample_n: int = 5,
        reliability: bool = False,
        ledger: str | None = None,
        remainder_accepted: int = 0,
        remainder_total: int = 0,
        call_fn: CallFn | None = None,
    ) -> dict[str, Any]:
        """Run the prompt test and answer the one success envelope."""
        code_rows = _validated_codes(codes)
        code_ids = [str(row["code_id"]) for row in code_rows]
        if sample_n < 0 or sample_n > SAMPLE_N_CEILING:
            raise ValidationError(
                f"sample_n must lie in [0, {SAMPLE_N_CEILING}].",
                remediation="Sample fewer units per call. Repeat calls for more coverage.",
            )
        wants_sample = bool(unit_ids or sample_n)
        units = await read_units(self._pool, tenant_id, unit_ids, sample_n) if wants_sample else []
        decisions = [
            await self._test_unit(
                str(unit["chunk_id"]), str(unit["text"]), template, code_rows, call_fn
            )
            for unit in units
        ]
        reliability_alpha = await self._reliability(tenant_id) if reliability else None
        seeded_errors = (
            await prompt_test_seeded.seeded_report(
                self._run_one(template, code_rows, call_fn),
                ledger,
                remainder_accepted,
                remainder_total,
            )
            if ledger is not None
            else None
        )
        return {
            "status": "success",
            "units_tested": len(decisions),
            "decisions": decisions,
            "summary": _summarize(decisions, code_ids),
            "reliability_alpha": reliability_alpha,
            "seeded_errors": seeded_errors,
        }

    async def _test_unit(
        self,
        unit_id: str,
        text: str,
        template: str | None,
        code_rows: list[dict[str, Any]],
        call_fn: CallFn | None,
    ) -> dict[str, Any]:
        """One unit: window, model call, parse; the row never raises."""
        window = _build_window(text, code_rows, template)
        raw = await self._call_model(window, call_fn)
        if raw.get("error"):
            row = {"unit_id": unit_id, "error_kind": "model", "error": str(raw["error"])}
            return {**row, "decisions": []}
        parsed, error = parse_decisions(raw, [str(r["code_id"]) for r in code_rows])
        if error:
            return {"unit_id": unit_id, "error_kind": "parse", "error": error, "decisions": []}
        decisions = [
            {
                "code_id": str(item.code_id),
                "decision": item.decision,
                "confidence": item.confidence,
                "evidence_quote": item.evidence_quote,
                "rationale": item.rationale,
            }
            for item in parsed.values()
        ]
        return {"unit_id": unit_id, "error_kind": None, "error": None, "decisions": decisions}

    async def _call_model(self, window: str, call_fn: CallFn | None) -> dict[str, Any]:
        """The live coder call, or the injected test double."""
        if call_fn is not None:
            return await call_fn(window)
        return await call_ollama(window, self._model, self._base_url)

    async def _reliability(self, tenant_id: UUID) -> dict[str, Any]:
        """The corpus reliability report through the one handler (no dup)."""
        from corpus_kb.handlers.coding_handler import CodingHandler

        return await CodingHandler(self._pool).handle_reliability(tenant_id)

    def _run_one(
        self,
        template: str | None,
        code_rows: list[dict[str, Any]],
        call_fn: CallFn | None,
    ) -> prompt_test_seeded.RunOne:
        """One coding pass bound to this test's template and codes."""

        async def run(unit_id: str, text: str) -> dict[str, Any]:
            return await self._test_unit(unit_id, text, template, code_rows, call_fn)

        return run


def _build_window(
    text: str,
    code_rows: list[dict[str, Any]],
    template: str | None,
) -> str:
    """The coder window: an authored template, or the default frame.

    The template path rides the one renderer (``prompt_templates``): the
    sandbox, the strict undefined names, and the token ceiling all come
    from there, never from this module.
    """
    try:
        parsed = parse_prompt_template({"text": template}, "prompt-test") if template else None
        return build_window(text, code_rows, None, None, parsed)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _validated_codes(codes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The candidate-code rows the window contract needs, capped at five."""
    if not isinstance(codes, list) or not codes:
        raise ValidationError("codes must be a non-empty JSON array of code rows.")
    if len(codes) > MAX_CANDIDATE_CODES:
        raise ValidationError(f"codes carries at most {MAX_CANDIDATE_CODES} candidate codes.")
    validated: list[dict[str, Any]] = []
    for index, row in enumerate(codes):
        if not isinstance(row, dict):
            raise ValidationError(f"codes[{index}] must be a JSON object.")
        for field_name in ("code_id", *_CODE_FIELDS):
            value = row.get(field_name)
            if not isinstance(value, str) or not value:
                raise ValidationError(f"codes[{index}] needs a non-empty '{field_name}' string.")
        validated.append(row)
    return validated


def _summarize(decisions: list[dict[str, Any]], code_ids: list[str]) -> dict[str, object]:
    """Per-code counts plus the failure counts; deterministic key order."""
    tally: dict[str, _CodeTally] = {code_id: _CodeTally() for code_id in code_ids}
    model_errors = 0
    parse_failures = 0
    for row in decisions:
        if row["error_kind"] == "model":
            model_errors += 1
        elif row["error_kind"] == "parse":
            parse_failures += 1
        for item in row["decisions"]:
            slot = tally.get(str(item["code_id"]))
            if slot is None:
                continue
            if item["decision"] == "assign":
                slot.assign += 1
            elif item["decision"] == "reject":
                slot.reject += 1
            slot.confidence_sum += float(item["confidence"])
            slot.confidence_n += 1
    summary: dict[str, object] = {
        code_id: {
            "assign": slot.assign,
            "reject": slot.reject,
            "mean_confidence": (
                slot.confidence_sum / slot.confidence_n if slot.confidence_n else None
            ),
        }
        for code_id, slot in tally.items()
    }
    return {"codes": summary, "model_errors": model_errors, "parse_failures": parse_failures}
