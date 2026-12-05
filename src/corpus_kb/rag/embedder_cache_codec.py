"""The halfvec text codec for the embedding cache (perf W3-e, hot path 9).

Postgres serves ``halfvec(2560)`` as ``'[v, v, ...]'`` text and takes the
same text back on write. The format is a wire format: what the encoder
writes must parse back to the same floats, element for element. The W0
bench probe and the codec tests pin the exact text, so a change here is a
measured, byte-checked change (docs/research/perf-w3e).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any


def _vector_of(row: Any) -> list[float]:
    """Parse a vector column: halfvec text on Postgres, a list on DuckDB.

    The text branch maps C-level ``float`` over the comma parts. The json
    and numpy parsers measure slower (docs/research/perf-w3e).
    """
    raw = row["vector"]
    if isinstance(raw, str):
        return list(map(float, raw.strip("[ ]").split(",")))
    return [float(part) for part in raw]


def _vector_value(vector: list[float], is_duckdb: bool) -> Sequence[float] | str:
    """Bind-ready vector: a plain list on DuckDB, halfvec text on Postgres.

    ``json.dumps`` emits the exact ``repr`` text for float elements at C
    speed, so the per-part join loop dies (docs/research/perf-w3e).
    """
    if is_duckdb:
        return vector
    return json.dumps(vector, separators=(",", ""))
