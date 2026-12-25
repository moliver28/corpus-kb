"""The block tree for textbook plans: depth, parents, heading lines, page pieces."""

from __future__ import annotations

from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark
from corpus_kb.ingestion.strategies.textbook_toc import (
    MIN_BLOCK_CHARS,
    ROLE_INDEX,
    ROLES,
    TextPiece,
    TocNode,
    attribute_pages,
    build_toc_tree,
    node_path,
    normalize_title,
    page_owner,
    path_key,
    strip_numbering,
)


def test_build_toc_tree_keeps_depth_and_parent():
    bookmarks = [
        OutlineBookmark("Preface", 3, 0),
        OutlineBookmark("Chapter 1. Intro", 10, 0),
        OutlineBookmark("1.1 Themes*", 12, 1),
        OutlineBookmark("Chapter 2. Next", 30, 0),
    ]
    pages = [""] * 40
    nodes = build_toc_tree(bookmarks, pages, frozenset())
    assert [n.title for n in nodes] == [
        "Preface",
        "Chapter 1. Intro",
        "1.1 Themes",
        "Chapter 2. Next",
    ]
    assert (nodes[2].parent, nodes[2].level, nodes[2].end_page) == (1, 1, 29)
    assert nodes[0].end_page == 9


def test_build_toc_tree_normalizes_skipped_depth():
    nodes = build_toc_tree(
        [OutlineBookmark("A", 1, 0), OutlineBookmark("B", 5, 2)], ["x" * 50] * 9, frozenset()
    )
    assert (nodes[1].level, nodes[1].parent) == (1, 0)


def test_build_toc_tree_no_bookmarks_yields_one_root():
    nodes = build_toc_tree([], ["x"] * 4, frozenset({"Key Terms"}))
    assert [(n.kind, n.start_page, n.end_page, n.level) for n in nodes] == [("root", 1, 4, 0)]


def test_short_heading_block_merges_into_parent():
    pages = ["body text " * 40 + "\nKey Terms\nsmall"] + ["tail " * 10] * 3
    nodes = build_toc_tree([OutlineBookmark("1.1 Cell", 1, 0)], pages, frozenset({"key terms"}))
    assert [n.title for n in nodes] == ["1.1 Cell"]


def test_attribute_pages_splits_at_heading_and_drops_the_line():
    pages = ["before " * 60 + "\nSummary\n" + "after " * 60, "more " * 60]
    nodes = build_toc_tree([OutlineBookmark("1.1 Cell", 1, 0)], pages, frozenset({"summary"}))
    pieces = attribute_pages(nodes, pages)
    assert [(p.node, p.page) for p in pieces] == [(0, 1), (1, 1), (1, 2)]
    assert all("Summary" not in p.text for p in pieces)


def test_path_key_joins_ancestor_titles():
    nodes = build_toc_tree(
        [OutlineBookmark("Chapter 1. A", 1, 0), OutlineBookmark("1.1 B", 1, 1)],
        ["x"] * 2,
        frozenset(),
    )
    assert path_key(nodes, 1) == "Chapter 1. A / 1.1 B"
    assert strip_numbering("3.2. Phases of Matter*") == "Phases of Matter"


# ---------------------------------------------------------------------------
# Added coverage: the facts Lanes B and C build on
# ---------------------------------------------------------------------------


def test_roles_form_the_closed_ordered_set():
    assert ROLES == (
        "concept",
        "summary",
        "key_terms",
        "exercises",
        "references",
        "index",
        "front_matter",
        "appendix",
    )
    assert [ROLE_INDEX[role] for role in ROLES] == list(range(8))
    assert MIN_BLOCK_CHARS == 200


def test_root_block_carries_the_default_title_and_the_book_text():
    nodes = build_toc_tree([], ["one", "", "two"], frozenset())
    assert (nodes[0].title, nodes[0].parent) == ("(whole book)", None)
    assert nodes[0].text == "one\ntwo"


def test_heading_block_hangs_under_its_bookmark_with_its_own_text():
    pages = ["intro " * 40 + "\nSummary\n" + "recap " * 60, "more recap " * 40]
    nodes = build_toc_tree([OutlineBookmark("1.1 Cell", 1, 0)], pages, frozenset({"summary"}))
    heading = nodes[1]
    assert (heading.kind, heading.level, heading.parent, heading.start_page, heading.end_page) == (
        "heading",
        1,
        0,
        1,
        2,
    )
    assert node_path(nodes, 1) == ["1.1 Cell", "Summary"]
    assert heading.text.startswith("recap") and "Summary" not in heading.text
    assert "intro" in nodes[0].text and "recap" not in nodes[0].text


def test_bookmarks_sort_by_page_and_clamp_to_the_book():
    bookmarks = [
        OutlineBookmark("Late", 99, 0),
        OutlineBookmark("B", 3, 0),
        OutlineBookmark("A", 2, 0),
    ]
    nodes = build_toc_tree(bookmarks, ["x"] * 4, frozenset())
    assert [(n.title, n.start_page, n.end_page) for n in nodes] == [
        ("A", 2, 2),
        ("B", 3, 3),
        ("Late", 4, 4),
    ]


def test_bookmark_title_line_does_not_open_a_duplicate_heading():
    pages = ["Key Terms\n" + "term definition " * 40, "more " * 50]
    nodes = build_toc_tree([OutlineBookmark("Key Terms", 1, 0)], pages, frozenset({"key terms"}))
    assert [(n.title, n.kind) for n in nodes] == [("Key Terms", "bookmark")]


def test_attribute_pages_gives_each_page_to_the_deepest_open_block():
    nodes = [
        TocNode("Ch 1", 0, "bookmark", 1, 3, None, ""),
        TocNode("1.1", 1, "bookmark", 2, 2, 0, ""),
    ]
    pieces = attribute_pages(nodes, ["one", "two", "three"])
    assert [(p.node, p.page) for p in pieces] == [(0, 1), (1, 2), (0, 3)]
    assert pieces[0] == TextPiece(node=0, page=1, text="one")


def test_unsplit_page_text_comes_back_unchanged_and_blank_pages_yield_no_piece():
    pages = ["  keep the edges \n", ""]
    nodes = build_toc_tree([], pages, frozenset())
    assert [(p.node, p.page, p.text) for p in attribute_pages(nodes, pages)] == [(0, 1, pages[0])]


def test_page_owner_names_the_block_open_at_a_page_start():
    pages = ["body " * 50 + "\nSummary\n" + "recap " * 60, "more " * 50, "last " * 50]
    bookmarks = [OutlineBookmark("1.1 Cell", 1, 0), OutlineBookmark("1.2 Next", 3, 0)]
    nodes = build_toc_tree(bookmarks, pages, frozenset({"summary"}))
    assert [page_owner(nodes, page) for page in (1, 2, 3, 4)] == [0, 1, 2, None]


def test_title_helpers_normalize_and_strip_numbering():
    assert normalize_title("  a   b * ") == "a b"
    assert strip_numbering("Chapter 12. The Cell") == "The Cell"
    assert strip_numbering("Appendix B: Data Tables") == "Data Tables"
    assert strip_numbering("3.2 Phases of Matter") == "Phases of Matter"
    assert strip_numbering("Preface") == "Preface"
    assert strip_numbering("Chapter 10") == "Chapter 10"


def test_toc_node_identity_ignores_kind_and_text():
    assert TocNode("A", 0, "bookmark", 1, 2, None, "x") == TocNode(
        "A", 0, "heading", 1, 2, None, ""
    )


def test_dropping_a_short_heading_keeps_later_siblings_parent_links():
    pages = [
        "part one " * 40 + "\nKey Terms\nsmall",
        "section two " * 40 + "\nSummary\n" + "recap " * 60,
    ]
    marks = [OutlineBookmark("1.1 Cell", 1, 0)]
    nodes = build_toc_tree(marks, pages, frozenset({"key terms", "summary"}))
    assert [n.title for n in nodes] == ["1.1 Cell", "Summary"]
    assert (nodes[1].parent, nodes[1].start_page) == (0, 2)
