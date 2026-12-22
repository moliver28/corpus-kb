"""The lexical read pair over a canned world (offline, no vectors).

The MinHash core is deterministic by construction (fixed keyed BLAKE2b
permutations), so these tests pin the ranking, the abstain envelope,
and the row shape the catalogue declares.
"""

from __future__ import annotations

from typing import Any

import pytest

from corpus_kb.tools import lexical_similar_tools as lex

_SEED = "00000000-0000-0000-0000-000000000001"
_OTHER = "00000000-0000-0000-0000-000000000002"
_THIRD = "00000000-0000-0000-0000-000000000003"


class _FakePool:
    """Stand-in pool: the tool never touches it directly (reads stubbed)."""


def _rows(*pairs: tuple[str, str, str]) -> list[dict[str, Any]]:
    return [{"chunk_id": cid, "text": text, "source": source} for cid, text, source in pairs]


@pytest.fixture
def window(monkeypatch: pytest.MonkeyPatch):
    """Stub the chunk-window read; carries the rows each test sets."""
    from types import SimpleNamespace

    state = SimpleNamespace(rows=_rows(), seen=[])

    async def _rows_fn(pool: object, *, tenant_id: str, limit: int) -> list[dict[str, Any]]:
        state.seen.append((tenant_id, limit))
        return state.rows[:limit]

    monkeypatch.setattr("corpus_kb.handlers.query_lexical_reads.chunk_text_rows", _rows_fn)
    return state


window.rows = _rows()


# ---------------------------------------------------------------------------
# The pure MinHash core: determinism + shape
# ---------------------------------------------------------------------------


def test_signature_is_deterministic_and_fixed_length() -> None:
    first = lex.signature("the quick brown fox jumps")
    second = lex.signature("the quick brown fox jumps")
    assert first == second
    assert len(first) == lex.SIGNATURE_LENGTH


def test_identical_text_scores_one_and_disjoint_scores_zero() -> None:
    sig = lex.signature("alpha beta gamma delta")
    assert lex.similarity(sig, sig) == 1.0
    assert lex.similarity(sig, lex.signature("totally different words here")) < 0.2
    assert lex.similarity((), sig) == 0.0


# ---------------------------------------------------------------------------
# lexical_similar: ranking, row shape, abstain
# ---------------------------------------------------------------------------


async def test_similar_ranks_by_overlap_desc_and_pins_the_row_shape(window) -> None:
    window.rows = _rows(
        (_SEED, "alpha beta gamma delta", "seed.txt"),
        (_OTHER, "alpha beta gamma epsilon", "a.txt"),
        (_THIRD, "nothing alike at all", "c.txt"),
    )

    envelope = await lex.lexical_similar(_FakePool(), _SEED, k=10)

    assert envelope["status"] == "success"
    rows = envelope["result"]
    assert rows, "an overlapping neighbor is found without any vector"
    assert set(rows[0]) == {"chunk_id", "score", "source"}
    assert rows[0]["chunk_id"] == _OTHER
    assert rows[0]["score"] > 0.0
    assert all(row["chunk_id"] != _SEED for row in rows), "the seed never ranks itself"
    assert all(row["chunk_id"] != _THIRD for row in rows), "zero-overlap rows stay out"


async def test_similar_tiebreak_is_chunk_id_ascending(window) -> None:
    window.rows = _rows(
        (_SEED, "alpha beta gamma delta", "seed.txt"),
        (_THIRD, "alpha beta gamma delta", "z.txt"),
        (_OTHER, "alpha beta gamma delta", "a.txt"),
    )

    envelope = await lex.lexical_similar(_FakePool(), _SEED, k=10)

    rows = envelope["result"]
    assert [row["chunk_id"] for row in rows] == [_OTHER, _THIRD], "identical scores tie by id"


async def test_similar_respects_k(window) -> None:
    window.rows = _rows(
        (_SEED, "alpha beta gamma delta", "seed.txt"),
        (_OTHER, "alpha beta gamma epsilon", "a.txt"),
        (_THIRD, "alpha beta delta epsilon", "c.txt"),
    )

    envelope = await lex.lexical_similar(_FakePool(), _SEED, k=1)

    assert len(envelope["result"]) == 1


async def test_similar_abstains_when_the_seed_is_absent(window) -> None:
    window.rows = _rows((_OTHER, "alpha beta gamma delta", "a.txt"))

    envelope = await lex.lexical_similar(_FakePool(), _SEED, k=10)

    assert envelope["status"] == "unavailable"
    assert envelope["reason"] == lex.LEXICAL_SEED_REASON
    assert envelope["remedy"] == lex.LEXICAL_SEED_REMEDY
    assert envelope["result"] == []


async def test_similar_seed_outside_the_window_names_the_window(window, monkeypatch) -> None:
    """A corpus cut past the seed must not claim the seed is not in the corpus."""
    monkeypatch.setattr(lex, "MAX_CHUNK_WINDOW", 2)
    window.rows = _rows(
        (_OTHER, "alpha beta gamma", "a.txt"),
        (_THIRD, "delta epsilon zeta", "c.txt"),
        ("00000000-0000-0000-0000-000000000004", "eta theta", "d.txt"),
    )
    seen: list[str] = []

    async def _present(pool: object, *, tenant_id: str, chunk_id: str) -> bool:
        seen.append(chunk_id)
        return True

    monkeypatch.setattr("corpus_kb.handlers.query_lexical_reads.chunk_exists", _present)

    envelope = await lex.lexical_similar(_FakePool(), _SEED, k=10)

    assert seen == [_SEED], "the probe asks chunks for the seed id"
    assert envelope["status"] == "unavailable"
    assert envelope["reason"] == lex.LEXICAL_WINDOW_REASON
    assert envelope["remedy"] == lex.LEXICAL_WINDOW_REMEDY


async def test_similar_seed_truly_absent_keeps_the_ingest_reason(window, monkeypatch) -> None:
    """The probe's no answer keeps the factual not-found reason."""
    monkeypatch.setattr(lex, "MAX_CHUNK_WINDOW", 2)
    window.rows = _rows(
        (_OTHER, "alpha beta gamma", "a.txt"),
        (_THIRD, "delta epsilon zeta", "c.txt"),
        ("00000000-0000-0000-0000-000000000004", "eta theta", "d.txt"),
    )

    async def _absent_from_chunks(pool: object, *, tenant_id: str, chunk_id: str) -> bool:
        return False

    monkeypatch.setattr("corpus_kb.handlers.query_lexical_reads.chunk_exists", _absent_from_chunks)

    envelope = await lex.lexical_similar(_FakePool(), _SEED, k=10)

    assert envelope["reason"] == lex.LEXICAL_SEED_REASON
    assert envelope["remedy"] == lex.LEXICAL_SEED_REMEDY


# ---------------------------------------------------------------------------
# lexical_duplicates: LSH pairs, best-overlap rows, empty corpus
# ---------------------------------------------------------------------------


async def test_duplicates_ranks_pair_overlap_with_sources(window) -> None:
    window.rows = _rows(
        (_SEED, "alpha beta gamma delta", "doc1.txt"),
        (_OTHER, "alpha beta gamma delta", "doc2.txt"),
        (_THIRD, "nothing alike at all here", "doc3.txt"),
    )

    envelope = await lex.lexical_duplicates(_FakePool(), k=10)

    rows = envelope["result"]
    assert envelope["status"] == "success"
    assert [row["chunk_id"] for row in rows] == [_SEED, _OTHER]
    assert rows[0]["source"] == "doc1.txt"
    assert rows[0]["score"] == rows[1]["score"], "an identical pair ties"


async def test_duplicates_empty_corpus_is_an_empty_success(window) -> None:
    window.rows = []

    envelope = await lex.lexical_duplicates(_FakePool(), k=10)

    assert envelope == {
        "status": "success",
        "result": [],
        "reason": None,
        "remedy": None,
        "window_truncated": False,
    }


async def test_window_exactly_full_is_not_truncated(window, monkeypatch) -> None:
    """Exactly MAX rows is a whole corpus, not a prefix: no cut, no flag."""
    monkeypatch.setattr(lex, "MAX_CHUNK_WINDOW", 3)
    window.rows = [
        {"chunk_id": f"{i:08x}-0000-0000-0000-000000000000", "text": f"text {i}", "source": "s"}
        for i in range(3)
    ]

    envelope = await lex.lexical_duplicates(_FakePool(), k=2)

    assert envelope["window_truncated"] is False
    assert envelope["status"] == "success"


async def test_window_truncated_flags_only_a_cut_window(window, monkeypatch) -> None:
    """One row past the window proves the prefix: flag it, keep MAX rows."""
    monkeypatch.setattr(lex, "MAX_CHUNK_WINDOW", 3)
    window.rows = [
        {"chunk_id": f"{i:08x}-0000-0000-0000-000000000000", "text": f"text {i}", "source": "s"}
        for i in range(4)
    ]

    envelope = await lex.lexical_duplicates(_FakePool(), k=2)

    assert envelope["window_truncated"] is True
    assert window.seen[-1][1] == 4, "the read asks for one row past the window"
    assert envelope["status"] == "success"


async def test_duplicates_k_caps_rows(window) -> None:
    window.rows = _rows(
        (_SEED, "alpha beta gamma delta", "doc1.txt"),
        (_OTHER, "alpha beta gamma delta", "doc2.txt"),
        (_THIRD, "alpha beta gamma delta", "doc3.txt"),
    )

    envelope = await lex.lexical_duplicates(_FakePool(), k=2)

    assert len(envelope["result"]) == 2
