"""Byte-identity pins for the embed-cache halfvec codec (perf W3-e).

The cache stores halfvec text on Postgres and float lists on DuckDB. The
text format is a wire format: whatever the encoder writes must parse back
to the same floats, element for element, sign for sign. These tests pin
the exact text (``repr`` per float, comma-separated, bracketed), the
round trip on 2560-dim fixtures with edge values, and the two paths that
must never touch the codec (degraded stores, width-mismatched rows).
"""

from __future__ import annotations

from typing import Any

import pytest

from corpus_kb.rag.embedder_cache import SCHEMA_EMBEDDING_WIDTH, _vector_of, _vector_value

_DIM = SCHEMA_EMBEDDING_WIDTH


def _canonical_text(vector: list[float]) -> str:
    """The original halfvec text formula: repr per float, no spaces."""
    return "[" + ",".join(repr(float(part)) for part in vector) + "]"


def _probe_fixture() -> list[float]:
    """The bench probe fixture: 2560 values, 97-step cycle."""
    return [(index % 97) / 97.0 for index in range(_DIM)]


def _edge_fixture() -> list[float]:
    """2560 floats covering zero, signed zero, denormals, and extremes."""
    core = [
        0.0,
        -0.0,
        5e-324,
        1e-320,
        1.7976931348623157e308,
        -1.7976931348623157e308,
        -2.2250738585072014e-308,
        -1.5,
        3.141592653589793,
        1e-16,
        0.1,
        1234567.0,
    ]
    return (core * (_DIM // len(core) + 1))[:_DIM]


def _assert_same_floats(parsed: list[float], source: list[float]) -> None:
    """List equality plus repr equality, so a sign flip cannot hide."""
    assert parsed == source
    assert [repr(part) for part in parsed] == [repr(part) for part in source]
    assert all(type(part) is float for part in parsed)


def test_encode_matches_the_canonical_halfvec_text() -> None:
    """The written text is byte-identical to the original formula."""
    for vector in (_probe_fixture(), _edge_fixture()):
        assert _vector_value(vector, False) == _canonical_text(vector)


def test_round_trip_byte_identity_on_2560_dims() -> None:
    """decode(encode(v)) == v, element for element, on both fixtures."""
    for vector in (_probe_fixture(), _edge_fixture()):
        literal = _vector_value(vector, False)
        parsed = _vector_of({"vector": literal})
        _assert_same_floats(parsed, vector)


def test_decode_of_canonical_text_round_trips() -> None:
    """Text built by the original formula decodes to the source floats."""
    for vector in (_probe_fixture(), _edge_fixture()):
        parsed = _vector_of({"vector": _canonical_text(vector)})
        _assert_same_floats(parsed, vector)


def test_decode_accepts_spaces_after_commas() -> None:
    """Whitespace between elements parses: float() skips it natively."""
    vector = [1.5, -2.25, 0.0] * (_DIM // 3)
    spaced = "[" + ", ".join(repr(part) for part in vector) + "]"
    _assert_same_floats(_vector_of({"vector": spaced}), vector)


def test_duckdb_list_branch_is_unchanged() -> None:
    """DuckDB rows arrive as lists and pass through untouched."""
    vector = _edge_fixture()
    assert _vector_value(vector, True) is vector
    _assert_same_floats(_vector_of({"vector": list(vector)}), vector)


def test_degraded_zero_batch_stores_nothing() -> None:
    """A degraded (all-zero) batch never reaches the gateway write."""

    class RecordingGateway:
        """Gateway double that records every executemany call."""

        def __init__(self) -> None:
            self.calls: list[Any] = []

        async def executemany(self, sql: str, args: Any) -> None:
            self.calls.append((sql, args))

    from corpus_kb.rag.embedder_cache import EmbeddingCache

    gateway = RecordingGateway()
    cache = EmbeddingCache(gateway, "qwen3-embedding:4b", _DIM)
    cache.store_sync(["k1", "k2"], [[0.0] * _DIM, [0.0] * _DIM])
    assert gateway.calls == []


def test_narrow_row_is_never_served() -> None:
    """A row whose width differs from the schema width counts as a miss."""

    class NarrowGateway:
        """Gateway double serving one 4-wide row."""

        async def fetch(self, sql: str, *args: Any) -> list[dict[str, str]]:
            keys, _model = args
            if keys:
                return [{"sha256": keys[0], "vector": "[0.5,0.5,0.5,0.5]"}]
            return []

    import asyncio

    from corpus_kb.rag.embedder_cache import EmbeddingCache

    cache = EmbeddingCache(NarrowGateway(), "qwen3-embedding:4b", _DIM)
    found = asyncio.run(cache.lookup(["k1"]))
    assert found == {}


def test_malformed_text_raises_value_error() -> None:
    """Malformed halfvec text raises ``ValueError`` (the shipped behavior).

    The text branch maps ``float`` over the comma parts, so a part that
    is not float text raises. The cache treats the raise as a miss with
    a logged warning; these pins hold the raise at the codec itself.
    """
    for raw in ("1e,", "abc"):
        with pytest.raises(ValueError):
            _vector_of({"vector": raw})


def test_single_element_text_stays_green() -> None:
    """The one-element edge decodes: strip removes both brackets."""
    assert _vector_of({"vector": "[1.5]"}) == [1.5]
