"""The index reference parser on synthetic pages, no PDF needed.

The fixture walks the same outline shape the golden books have: one
``Index`` bookmark, then index page texts. The assertions pin the
Ruling 2 contract: nesting, cross reference exclusion, multi-page
spans, normalization merge, and the frozen round-trip (AM-1106).
"""

from __future__ import annotations

import pytest

from corpus_kb.eval.textbook_index_reference import (
    FORMAT_VERSION,
    IndexReference,
    normalize_headword,
    parse_index,
)
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark

INDEX_TEXT = """\
active transport, 12, 45
ATP synthase, 7-9
cell membrane
    fluid mosaic model, 20
diffusion, 3
facilitated diffusion, see diffusion
3D structure, 11
Cell  Membrane, 22
osmosis
    31, 40
"""


def _reference() -> IndexReference:
    bookmarks = [OutlineBookmark("Chapter 1", 1, 1), OutlineBookmark("Index", 3, 1)]
    pages = ["front", "more front", INDEX_TEXT, "index"]
    digest = "a" * 64
    parsed = parse_index(bookmarks, pages, digest)
    assert parsed is not None
    return parsed


def test_normalize_headword_is_nfkc_casefold_space_collapsed() -> None:
    assert normalize_headword("Cell  Membrane") == "cell membrane"
    assert normalize_headword("\u212bngstr\u00f6m") == normalize_headword("ångström")
    assert normalize_headword("  A\tB ") == "a b"


def test_entries_merge_on_normalized_key_with_parent_nesting() -> None:
    ref = _reference()
    keys = [entry.key for entry in ref.entries]
    assert "cell membrane" in keys
    assert "fluid mosaic model" in keys
    membrane = next(entry for entry in ref.entries if entry.key == "cell membrane")
    mosaic = next(entry for entry in ref.entries if entry.key == "fluid mosaic model")
    assert mosaic.parent == membrane.key
    assert membrane.parent is None


def test_crossrefs_are_excluded_and_counted() -> None:
    ref = _reference()
    assert ref.crossref_count == 1
    assert ref.crossrefs == ("facilitated diffusion, see diffusion",)
    assert "facilitated diffusion" not in [entry.key for entry in ref.entries]


def test_multi_page_entry_is_one_concept_with_a_span() -> None:
    ref = _reference()
    atp = next(entry for entry in ref.entries if entry.key == "atp synthase")
    assert atp.pages == (7, 8, 9)
    assert atp.page_span == 3


def test_raw_spellings_merge_but_survive_as_provenance() -> None:
    ref = _reference()
    membrane = next(entry for entry in ref.entries if entry.key == "cell membrane")
    assert len(membrane.raws) == 2
    assert "Cell  Membrane" in membrane.raws
    assert ref.collision_lines == 1


def test_bare_page_list_continues_the_previous_entry() -> None:
    ref = _reference()
    osmosis = next(entry for entry in ref.entries if entry.key == "osmosis")
    assert osmosis.pages == (31, 40)


def test_symbol_headword_is_kept_as_an_entry() -> None:
    ref = _reference()
    assert "3d structure" in [entry.key for entry in ref.entries]


def test_no_index_bookmark_gives_none() -> None:
    bookmarks = [OutlineBookmark("Chapter 1", 1, 1)]
    assert parse_index(bookmarks, ["body"], "d" * 64) is None


def test_freeze_round_trip_preserves_every_field() -> None:
    ref = _reference()
    assert ref.format_version == FORMAT_VERSION
    restored = IndexReference.from_json(ref.to_json())
    assert restored == ref


def test_from_json_rejects_a_foreign_version() -> None:
    body = '{"format_version": "textbook-index-reference/0", "book_digest": "x"}'
    with pytest.raises(ValueError, match="format"):
        IndexReference.from_json(body)
