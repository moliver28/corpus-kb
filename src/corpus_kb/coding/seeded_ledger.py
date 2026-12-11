"""Seeded-error sidecar ledger (JSON Lines).

The ledger is a sidecar file in a run directory, not a database table. One
row per planted unit: the clean field value, the contaminated value after
harness verification, and whether the creation was accepted. Dropped units
carry ``after: null`` and ``accepted: false`` — a drop is data, never a
fabricated success. ``load_ledger`` is the reader the estimator lane builds
on.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from corpus_kb.coding.structured_output import decode_json
from corpus_kb.errors import NotFoundError, ValidationError

LEDGER_FILENAME: Final[str] = "seeded_ledger.jsonl"

_LEDGER_KEYS: Final[frozenset[str]] = frozenset(
    {"unit_id", "error_type", "before", "after", "accepted"}
)


@dataclass(frozen=True)
class LedgerRow:
    """One ledger row. ``before``/``after`` are the edited field values."""

    unit_id: str
    error_type: str
    before: str
    after: str | None
    accepted: bool


def write_ledger(path: Path, rows: list[LedgerRow]) -> None:
    """Write the ledger to one JSON Lines file. Overwrites any old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(
            {
                "unit_id": row.unit_id,
                "error_type": row.error_type,
                "before": row.before,
                "after": row.after,
                "accepted": row.accepted,
            },
            ensure_ascii=False,
        )
        for row in rows
    ]
    text = "\n".join(lines) + "\n" if lines else ""
    path.write_text(text, encoding="utf-8")


def load_ledger(path: Path) -> list[LedgerRow]:
    """Read a ledger back in file order.

    Raises:
        NotFoundError: The file does not exist.
        ValidationError: A line is not a JSON object with the exact row keys
            and value types.
    """
    if not path.is_file():
        raise NotFoundError(f"Seeded-error ledger not found: {path}")
    rows: list[LedgerRow] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        decoded = decode_json(line)
        if decoded is None:
            raise ValidationError(f"Ledger line {number} is not a JSON object.")
        if frozenset(decoded) != _LEDGER_KEYS:
            raise ValidationError(f"Ledger line {number} does not hold the exact row keys.")
        for key in ("unit_id", "error_type", "before"):
            if not isinstance(decoded[key], str):
                raise ValidationError(f"Ledger line {number}: '{key}' must be a string.")
        after = decoded["after"]
        if after is not None and not isinstance(after, str):
            raise ValidationError(f"Ledger line {number}: 'after' must be a string or null.")
        if not isinstance(decoded["accepted"], bool):
            raise ValidationError(f"Ledger line {number}: 'accepted' must be a boolean.")
        rows.append(
            LedgerRow(
                unit_id=decoded["unit_id"],
                error_type=decoded["error_type"],
                before=decoded["before"],
                after=after,
                accepted=decoded["accepted"],
            )
        )
    return rows
