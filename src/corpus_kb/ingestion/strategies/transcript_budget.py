"""Token-budget splitting for transcript turns (issue #791 split).

Greedy turn-boundary split at the 0.8x2048-token budget; oversized turns
hard-split with the configured tokenizer seam.
"""

from __future__ import annotations

from collections.abc import Mapping

from ...domain.transcript import TurnSpec
from ..base import TOKEN_BUDGET_CHARS
from ..tokenizer import hard_split_text


def split_to_budget(
    subset: list[TurnSpec],
    warnings: list[str],
    config: Mapping[str, object] | None = None,
) -> list[list[TurnSpec]]:
    """Greedy turn-boundary split at the token budget; oversized turns hard-split."""
    parts: list[list[TurnSpec]] = []
    current: list[TurnSpec] = []
    current_len = 0
    for turn in subset:
        turn_len = len(turn.speaker) + len(turn.text) + 2
        if turn_len > TOKEN_BUDGET_CHARS:
            if current:
                parts.append(current)
                current, current_len = [], 0
            warnings.append(f"turn seq={turn.seq} exceeds token budget; hard-split")
            parts.extend([piece] for piece in _hard_split_turn(turn, config, warnings))
            continue
        if current and current_len + turn_len > TOKEN_BUDGET_CHARS:
            parts.append(current)
            current, current_len = [], 0
        current.append(turn)
        current_len += turn_len
    if current:
        parts.append(current)
    return parts or [[]]


def _hard_split_turn(
    turn: TurnSpec,
    config: Mapping[str, object] | None = None,
    warnings: list[str] | None = None,
) -> list[TurnSpec]:
    # Budget accounts for the render overhead ("Speaker: " + newline) so each
    # piece's rendered line stays within the token budget. With
    # ``ingestion.tokenizer: semchunk`` the split lands on sentence or word
    # boundaries with native offsets (tokenizer.hard_split_text); the
    # default stays the historical fixed char slices, byte for byte.
    budget = max(TOKEN_BUDGET_CHARS - len(turn.speaker) - 2, 1)
    pieces = hard_split_text(turn.text, budget_chars=budget, config=config, warnings=warnings)
    return [
        TurnSpec(seq=turn.seq, speaker=turn.speaker, text=piece, role=turn.role) for piece in pieces
    ]
