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


def test_wrapped_headword_joins_its_flush_left_entry_line() -> None:
    bookmarks = [OutlineBookmark("Index", 1, 1)]
    pages = [
        "rough endoplasmic\nreticulum (rer), 61\nlaw of\nindependent assortment, 191\n",
    ]
    parsed = parse_index(bookmarks, pages, "b" * 64)
    assert parsed is not None
    keys = [entry.key for entry in parsed.entries]
    assert "rough endoplasmic reticulum (rer)" in keys
    assert "law of independent assortment" in keys
    assert parsed.hygiene["h1_continuation_merged"] == 2


def test_parent_heading_with_indented_children_never_joins() -> None:
    bookmarks = [OutlineBookmark("Index", 1, 1)]
    pages = [
        "cell wall\n    bacterial, 168\n    plant, 190\ndiffusion, 3\n",
    ]
    parsed = parse_index(bookmarks, pages, "c" * 64)
    assert parsed is not None
    wall = next(entry for entry in parsed.entries if entry.key == "cell wall")
    assert wall.parent is None
    child = next(entry for entry in parsed.entries if entry.key == "bacterial")
    assert child.parent == "cell wall"
    assert parsed.hygiene["h1_continuation_merged"] == 0


def test_dividers_and_footers_drop_with_counts() -> None:
    bookmarks = [OutlineBookmark("Index", 1, 1)]
    pages = [
        "a\nk\nosmosis, 31\nthis content is available for free at http://cnx.org/content/col11487/1.\n",
    ]
    parsed = parse_index(bookmarks, pages, "d" * 64)
    assert parsed is not None
    keys = [entry.key for entry in parsed.entries]
    assert keys == ["osmosis"]
    assert parsed.hygiene["h3_dividers_dropped"] == 2
    assert parsed.hygiene["h4_boilerplate_dropped"] == 1


def test_trailing_comma_residue_repairs_into_one_entry() -> None:
    bookmarks = [OutlineBookmark("Index", 1, 1)]
    pages = [
        "absorption spectrum, 130,\ninterstitial cells of leydig, 508,\n",
    ]
    parsed = parse_index(bookmarks, pages, "e" * 64)
    assert parsed is not None
    keys = [entry.key for entry in parsed.entries]
    assert "absorption spectrum" in keys
    assert "interstitial cells of leydig" in keys
    assert parsed.hygiene["h2_residue_repaired"] == 2


def test_running_headers_drop_in_both_shapes_with_counts() -> None:
    bookmarks = [OutlineBookmark("Index", 1, 1)]
    pages = [
        "osmosis, 31\n628 INDEX\nbuffer, 56\nINDEX 629\nG0 phase, 147\n",
    ]
    parsed = parse_index(bookmarks, pages, "d" * 64)
    assert parsed is not None
    keys = [entry.key for entry in parsed.entries]
    assert keys == ["buffer", "g0 phase", "osmosis"]
    assert parsed.hygiene["h5_page_headers_dropped"] == 2


def test_page_list_never_glues_a_trailing_headword_digit() -> None:
    bookmarks = [OutlineBookmark("Index", 1, 1)]
    pages = [
        "F1, 181, 200\nP, 181, 200\n",
    ]
    parsed = parse_index(bookmarks, pages, "d" * 64)
    assert parsed is not None
    keys = [entry.key for entry in parsed.entries]
    assert keys == ["f1", "p"]
    f1 = next(entry for entry in parsed.entries if entry.key == "f1")
    assert f1.pages == (181, 200)


def test_join_needs_the_body_when_a_validator_is_pinned() -> None:
    bookmarks = [OutlineBookmark("Index", 2, 1)]
    body = "Anaerobic cellular respiration releases energy without oxygen."
    pages = [
        body,
        "anaerobic cellular\nrespiration, 114, 119\ndead zone, 562, 581\n",
    ]
    parsed = parse_index(bookmarks, pages, "d" * 64)
    assert parsed is not None
    keys = [entry.key for entry in parsed.entries]
    assert keys == ["anaerobic cellular respiration", "dead zone"]
    assert parsed.hygiene["h1_continuation_merged"] == 1
    assert parsed.hygiene["h1_join_rejected"] == 0


def test_join_rejects_when_the_body_lacks_the_merged_headword() -> None:
    bookmarks = [OutlineBookmark("Index", 2, 1)]
    body = "The marsh has no cytotoxic cells and no dead zones this year."
    pages = [
        body,
        "cytotoxic t lymphocyte (tc)\ndead zone, 562, 581\n",
    ]
    parsed = parse_index(bookmarks, pages, "d" * 64)
    assert parsed is not None
    keys = [entry.key for entry in parsed.entries]
    assert keys == ["cytotoxic t lymphocyte (tc)", "dead zone"]
    assert parsed.hygiene["h1_join_rejected"] == 1
    assert parsed.hygiene["h1_continuation_merged"] == 0


def test_pages_only_follow_joins_without_validation() -> None:
    bookmarks = [OutlineBookmark("Index", 2, 1)]
    body = "The book never mentions alternation here."
    pages = [
        body,
        "alternation of generations\n161, 176\n",
    ]
    parsed = parse_index(bookmarks, pages, "d" * 64)
    assert parsed is not None
    keys = [entry.key for entry in parsed.entries]
    assert keys == ["alternation of generations"]
    rescued = parsed.entries[0]
    assert rescued.pages == (161, 176)
    assert parsed.hygiene["h1_continuation_merged"] == 1


def test_reference_hygiene_round_trips_through_freeze() -> None:
    ref = _reference()
    restored = IndexReference.from_json(ref.to_json())
    assert restored.hygiene == ref.hygiene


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
