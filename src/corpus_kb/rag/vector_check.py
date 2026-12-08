"""The ONE stored-vector usability predicate (degraded-mode program, W7).

Every stored-vector consumer tells zero vectors from real ones with this
predicate. A vector is usable when it is not None, has the expected width,
and is not the all-zero degraded-mode marker. SQL-side stamp filters
(``degraded = FALSE``) are the cheap pre-filter where the stamp column
exists; this predicate is the in-memory backstop for rows written before
the stamp (or by paths that predate it). The query-side ``is_all_zero``
delegates its zero scan here, so the scan logic exists once.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np


def _all_zero(values: Sequence[float] | np.ndarray) -> bool:
    """True when every value is exact float zero (an empty vector is zero)."""
    if isinstance(values, np.ndarray):
        return not bool(values.any())
    return all(v == 0.0 for v in values)


def is_zero_vector(vector: Sequence[float] | np.ndarray | None) -> bool:
    """True when the vector is the all-zero degraded marker (None is not)."""
    return vector is not None and _all_zero(vector)


def is_usable_vector(vector: Sequence[float] | np.ndarray | None, width: int | None = None) -> bool:
    """True when the vector can serve a similarity read.

    Usable means: not None, the expected width (when a width is given),
    and not the all-zero degraded marker.
    """
    if vector is None:
        return False
    if width is not None and len(vector) != width:
        return False
    return not _all_zero(vector)
