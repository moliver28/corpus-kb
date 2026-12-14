"""G1 promotion mechanics (todo 13, r5, D5): explicit config, never silent writes.

Promotion of a G1 winner is an explicit committed config change. The default
``research.embedder`` block in ``config.yaml`` gains the winner. The automated
guard accepts 2560-dim models (parallel 2560 plane) and 1024-dim models
(legacy 1024 plane). Any other width halts promotion. Never pad vectors.
"""

from __future__ import annotations

from corpus_kb.dimensions import EMBEDDING_DIMENSIONS, RESEARCH_EMBEDDING_DIMENSIONS

PROMOTABLE_DIMENSIONS = EMBEDDING_DIMENSIONS
ALLOWED_PROMOTABLE_DIMENSIONS: frozenset[int] = frozenset(
    {RESEARCH_EMBEDDING_DIMENSIONS, PROMOTABLE_DIMENSIONS}
)


class NonPromotableDimensionsError(RuntimeError):
    """A G1 winner outside the supported widths (1024 or 2560) halts promotion."""


def assert_promotable(dimensions: int) -> None:
    """HALT unless the embedder emits a supported research width (1024 or 2560)."""
    if dimensions not in ALLOWED_PROMOTABLE_DIMENSIONS:
        allowed = " or ".join(str(d) for d in sorted(ALLOWED_PROMOTABLE_DIMENSIONS))
        raise NonPromotableDimensionsError(
            f"G1 winner emits {dimensions} dims. Only models that emit "
            f"{allowed} dims are promotable. Promotion halts until you change "
            "the config and migration. Never pad vectors."
        )
