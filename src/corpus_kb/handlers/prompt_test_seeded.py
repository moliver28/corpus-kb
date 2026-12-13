"""The prompt-test seeded-error block: the precision estimator's caller.

One seeded ledger (``coding/seeded_ledger.py``, the engine's sidecar) in,
one estimator report (``coding/seeded_precision.py``) out. The panel
units are coded twice — the clean ``before`` value and the seeded
``after`` value — so one call carries both runs. Text families only:
the speaker, quote, and registry families corrupt non-text fields, so
their rows stay in the audit as not_measured.

Seeded accounting without routing: the prompt test runs no confidence
bands, so a full valid parse is the ship signal (auto-accepted) and a
parse or model failure is the caught class. With routing data
available, a caller may supply routing-aware outcomes to the estimator
directly.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from corpus_kb.coding.seeded_ledger import LedgerRow, load_ledger
from corpus_kb.errors import ValidationError

#: One coding pass over one unit: (unit_id, field text) -> the row dict
#: the handler's _test_unit answers (error_kind, decisions, ...).
RunOne = Callable[[str, str], Awaitable[dict[str, Any]]]

_TEXT_FAMILIES = frozenset({"turn_text", "classification_decision"})


async def seeded_report(
    run_one: RunOne,
    ledger_path: str,
    remainder_accepted: int,
    remainder_total: int,
) -> dict[str, Any]:
    """Run both passes over the ledger's text panel and estimate."""
    from corpus_kb.coding.seeded_pack import load_pack
    from corpus_kb.coding.seeded_precision import (
        PanelDecision,
        estimate_run_report,
        load_defaults,
    )

    if remainder_total < 1:
        raise ValidationError(
            "The seeded block needs remainder_total: the accept count on the unseeded"
            " remainder of the seeded run.",
            remediation="Pass remainder_accepted and remainder_total from the seeded run.",
        )
    rows = load_ledger(Path(ledger_path))
    pack = load_pack()
    outcomes: list[PanelDecision] = []
    for row in rows:
        if not row.accepted:
            continue
        error_type = pack.types.get(row.error_type)
        if error_type is None:
            raise ValidationError(f"Ledger type {row.error_type} is not in the pack.")
        if error_type.family not in _TEXT_FAMILIES or row.after is None:
            continue
        clean = await _outcome(row, row.before, run_one)
        seeded = await _outcome(row, str(row.after), run_one)
        outcomes.append(
            PanelDecision(
                unit_id=row.unit_id,
                run_a_accepted=clean["accepted"],
                run_b_accepted=seeded["accepted"],
                run_a_decision=clean["signature"],
                run_b_decision=seeded["signature"],
            )
        )
    report = estimate_run_report(
        rows,
        outcomes,
        remainder_accepted,
        remainder_total,
        pack.mix_weights,
        load_defaults(),
    )
    report["note"] = "This op measures the text families; other families stay not_measured."
    return report


async def _outcome(row: LedgerRow, text: str, run_one: RunOne) -> dict[str, Any]:
    """One run's ship signal plus the decision signature."""
    result = await run_one(row.unit_id, text)
    signature = (
        ";".join(f"{item['code_id']}={item['decision']}" for item in result["decisions"])
        if result["error_kind"] is None
        else None
    )
    return {"accepted": result["error_kind"] is None, "signature": signature}
