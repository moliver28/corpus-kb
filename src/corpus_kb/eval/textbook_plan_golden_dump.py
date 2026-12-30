"""Dump the block paths of the golden books for hand labeling (task 10).

The dump builds each book's block tree from its outline and its heading
lines, then prints one row per block: ``<sha256>\\t<path>``. It prints
no role. A person labels each path later, with the codebook in the
plan, so the gold labels stay blind to the automatic labels.

Run: ``python -m corpus_kb.eval.textbook_plan_golden_dump``
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from corpus_kb.eval.golden_fetch import default_dir, load_manifest
from corpus_kb.eval.textbook_index_reference import (
    IndexReference,
    _index_start_page,
    parse_index,
)
from corpus_kb.ingestion.strategies.textbook_cache import file_sha256
from corpus_kb.ingestion.strategies.textbook_pages import (
    OutlineBookmark,
    hush_pdf_logs,
    open_pdf,
    read_outline,
)
from corpus_kb.ingestion.strategies.textbook_roles import CANDIDATE_HEADINGS
from corpus_kb.ingestion.strategies.textbook_toc import build_toc_tree, path_key

__all__ = [
    "GOLD_PATH",
    "GOLD_SCHEMA",
    "book_page_texts",
    "dump_rows",
    "index_reference_from_pdf",
    "load_gold",
    "main",
]

GOLD_SCHEMA = "textbook-plan-gold/1"
#: The packaged gold file: this lane's hand labels.
GOLD_PATH = Path(__file__).with_name("textbook_plan_golden.json")


def rows_for_book(bookmarks: list[OutlineBookmark], page_texts: list[str]) -> list[str]:
    """Every block path of one book, in page order.

    A path joins the titles from the top bookmark down to the block.
    The whole-book root block is not dumped: a book with no outline has
    no paths to label.
    """
    nodes = build_toc_tree(bookmarks, page_texts, CANDIDATE_HEADINGS)
    return [path_key(nodes, index) for index, node in enumerate(nodes) if node.kind != "root"]


def _page_texts(reader: Any, page_count: int) -> list[str]:
    """One text string per page; a page that fails to read gives ``""``."""
    pages: list[str] = []
    with hush_pdf_logs():
        for index in range(page_count):
            try:
                pages.append(reader.pages[index].extract_text() or "")
            except Exception:
                pages.append("")
    return pages


def book_page_texts(path: Path) -> tuple[str, list[OutlineBookmark], list[str]] | None:
    """Open one book: its sha256, bookmarks, and page texts.

    ``None`` means the file did not open as a PDF; the caller skips it
    and says so on stderr.
    """
    reader, note = open_pdf(path)
    if reader is None:
        print(f"book did not open: {path} ({note})", file=sys.stderr)
        return None
    try:
        bookmarks = read_outline(reader)
        texts = _page_texts(reader, len(reader.pages))
    finally:
        reader.close()
    return file_sha256(path), bookmarks, texts


def index_reference_from_pdf(path: Path) -> IndexReference | None:
    """Open one PDF, read the book's pages, and parse the index pages.

    All pages get read, not just the index: REF-H1 validates a joined
    headword against the body text, and the validator needs the body.
    Returns None when the file does not open or has no Index bookmark.
    The digest pins the bytes the parse came from.
    """
    reader, _note = open_pdf(path)
    if reader is None:
        return None
    try:
        bookmarks = read_outline(reader)
        start = _index_start_page(bookmarks)
        if start is None:
            return None
        texts = _page_texts(reader, len(reader.pages))
    finally:
        reader.close()
    return parse_index(bookmarks, texts, file_sha256(path))


def _dump_rows_and_shas(golden_dir: Path) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """The rows plus each book's sha256, so ``main`` hashes a book once."""
    rows: list[tuple[str, str]] = []
    shas: dict[str, str] = {}
    for book in load_manifest():
        path = golden_dir / book.filename
        if not path.exists():
            print(f"golden book missing (run golden_fetch): {book.filename}", file=sys.stderr)
            continue
        opened = book_page_texts(path)
        if opened is None:
            continue
        sha, bookmarks, texts = opened
        shas[book.filename] = sha
        rows.extend((book.filename, row) for row in rows_for_book(bookmarks, texts))
    return rows, shas


def dump_rows(golden_dir: Path) -> list[tuple[str, str]]:
    """One ``(book filename, block path)`` row per block, for every book."""
    rows, _ = _dump_rows_and_shas(golden_dir)
    return rows


def load_gold(path: Path = GOLD_PATH) -> dict[str, Any]:
    """The packaged gold file: hand labels keyed by path, per book."""
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def main(argv: list[str] | None = None) -> int:
    """Print one ``<sha256>\\t<path>`` row per block, for every book."""
    parser = argparse.ArgumentParser(description="Dump golden-book block paths for labeling.")
    parser.add_argument("--golden-dir", type=Path, default=None, help="The golden book directory.")
    args = parser.parse_args(argv)
    golden_dir = args.golden_dir.expanduser() if args.golden_dir else default_dir()
    rows, shas = _dump_rows_and_shas(golden_dir)
    for book, path in rows:
        print(f"{shas[book]}\t{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
