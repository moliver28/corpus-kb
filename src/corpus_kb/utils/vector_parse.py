"""Stored-embedding readers: pgvector text or a driver FLOAT[] list to numbers.

Both engines store the same values in two shapes: Postgres serves halfvec
as ``[v, v, ...]`` text (writer-controlled ``json.dumps`` output) and
DuckDB serves a ``FLOAT[k]`` list. The readers keep the historical
behavior byte for byte: the same float rounding, and the same answers or
errors on malformed or non-finite text (perf cut, 2026-12).
"""

from __future__ import annotations

import json

import numpy as np

__all__ = ["read_vector_array", "read_vector_doubles", "read_vector_float32"]


def read_vector_float32(raw: object) -> np.ndarray:
    """One stored embedding as float32; non-list JSON answers an empty array."""
    arr = read_vector_array(raw, np.float32)
    if arr is None:
        return np.zeros(0, dtype=np.float32)
    return arr


def read_vector_doubles(raw: object) -> list[float]:
    """One stored embedding as double-precision floats; empty list when not a list."""
    arr = read_vector_array(raw, np.float64)
    if arr is None:
        return []
    return arr.tolist()


def read_vector_array(raw: object, dtype: type) -> np.ndarray | None:
    """One stored embedding as a float array, or ``None`` when it is not a list.

    ``None`` means "valid JSON that was not a list" — the caller maps it to
    its own historical empty shape. Malformed text raises like the JSON
    read always did.
    """
    if isinstance(raw, str):
        arr = _fast_text_array(raw, dtype)
        if arr is not None:
            return arr
        parsed: object = json.loads(raw)
        if not isinstance(parsed, list):
            return None
        return np.asarray([float(value) for value in parsed], dtype=dtype)
    try:
        arr = np.asarray(raw, dtype=dtype)
    except (TypeError, ValueError):
        # Never hit on driver-typed FLOAT[] data; keeps any exotic input on
        # the historical string round trip, byte for byte.
        return read_vector_array(str(raw), dtype)
    if not np.isfinite(arr).all():
        # nan/inf (or a None the driver mapped to nan) used to ride the
        # string round trip into a JSON error; keep that behavior.
        return read_vector_array(str(raw), dtype)
    return arr


def _fast_text_array(raw: str, dtype: type) -> np.ndarray | None:
    """The C-level parse of bracketed text, or ``None`` for the JSON read.

    The wire format is writer-controlled, so a bracketed, comma-separated
    body parses at numpy speed with the same values as the double-rounded
    JSON read. Only a fully finite parse takes this path: nan/inf text
    rode the JSON read (and its error) before.
    """
    if raw[:1] == "[" and raw[-1:] == "]":
        body = raw[1:-1]
        if body and "[" not in body and "]" not in body:
            try:
                arr = np.asarray(body.split(","), dtype=dtype)
            except ValueError:
                return None  # a non-numeric token: the JSON read answers or raises
            if np.isfinite(arr).all():
                return arr
    return None
