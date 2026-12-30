"""Hand-label coverage tests for the golden-book block dump (plan task 10).

The suite is hermetic: the PDF reading seam is a fake reader, so the
tests run on CI without the ``scan`` extra. The one real-book test
skips when the golden books are not on disk.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from corpus_kb.eval.golden_fetch import GoldenBook, default_dir
from corpus_kb.eval.textbook_plan_golden_dump import (
    GOLD_PATH,
    GOLD_SCHEMA,
    book_page_texts,
    dump_rows,
    index_reference_from_pdf,
    load_gold,
    main,
    rows_for_book,
)
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark
from corpus_kb.ingestion.strategies.textbook_toc import ROLES

_BOOKS = ("ConceptsOfBiology-LR.pdf", "IntroductoryStatistics-OP.pdf", "Chemistry2e-OP.pdf")


class _FakeDest:
    """One fake outline entry: a title and a zero-based page."""

    def __init__(self, title: str, page: int) -> None:
        self.title = title
        self.page = page


class _FakePage:
    """One fake page; an empty text raises, like a broken page can."""

    def __init__(self, text: str) -> None:
        self._text = text

    def extract_text(self) -> str:
        if self._text == "raise":
            raise ValueError("broken page")
        return self._text


class _FakeReader:
    """The reader seam: pages, a flat outline, and a close method."""

    def __init__(self, texts: list[str], dests: list[_FakeDest]) -> None:
        self.pages = [_FakePage(text) for text in texts]
        self.outline: list[_FakeDest] = dests
        self.closed = False

    def get_destination_page_number(self, dest: _FakeDest) -> int:
        return dest.page

    def close(self) -> None:
        self.closed = True


@pytest.fixture(scope="module")
def golden_dir() -> Iterator[Path]:
    """The real golden book directory, when the books are on disk."""
    path = default_dir()
    if not path.is_dir() or not all((path / name).exists() for name in _BOOKS):
        pytest.skip("golden books are not on disk")
    return path


def test_rows_for_book_lists_paths_in_page_order() -> None:
    bookmarks = [
        OutlineBookmark("Chapter 1. Cells", 1, 0),
        OutlineBookmark("1.1 Themes", 2, 1),
        OutlineBookmark("Index", 4, 0),
    ]
    pages = ["intro text", "body " * 60 + "\nKey Terms\n" + "term " * 50, "more", "alpha, 1"]
    rows = rows_for_book(bookmarks, pages)
    assert rows == [
        "Chapter 1. Cells",
        "Chapter 1. Cells / 1.1 Themes",
        "Chapter 1. Cells / 1.1 Themes / Key Terms",
        "Index",
    ]


def test_book_page_texts_reads_pages_and_survives_a_broken_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = tmp_path / "fake.pdf"
    book.write_bytes(b"not really a pdf")
    reader = _FakeReader(["one", "raise", "three"], [_FakeDest("Preface", 0)])
    monkeypatch.setattr(
        "corpus_kb.eval.textbook_plan_golden_dump.open_pdf", lambda _: (reader, None)
    )
    sha, bookmarks, texts = book_page_texts(book)
    assert len(sha) == 64
    assert [(b.title, b.page, b.level) for b in bookmarks] == [("Preface", 1, 0)]
    assert texts == ["one", "", "three"]
    assert reader.closed is True


def test_book_page_texts_reports_a_book_that_fails_to_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    book = tmp_path / "fake.pdf"
    book.write_bytes(b"not really a pdf")
    assert book_page_texts(book) is None
    assert "did not open" in capsys.readouterr().err


def _fake_manifest(monkeypatch: pytest.MonkeyPatch, golden_dir: Path) -> None:
    book = GoldenBook(
        title="Fake", filename="fake.pdf", source_url="unused", sha256="x", license="CC-BY-4.0"
    )
    monkeypatch.setattr("corpus_kb.eval.textbook_plan_golden_dump.load_manifest", lambda: [book])
    reader = _FakeReader(["text"], [_FakeDest("Chapter 1. Start", 0)])
    monkeypatch.setattr(
        "corpus_kb.eval.textbook_plan_golden_dump.open_pdf", lambda _: (reader, None)
    )
    (golden_dir / "fake.pdf").write_bytes(b"fake bytes")


def test_dump_rows_and_main_print_sha_and_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_manifest(monkeypatch, tmp_path)
    rows = dump_rows(tmp_path)
    assert rows == [("fake.pdf", "Chapter 1. Start")]
    code = main(["--golden-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert len(out.splitlines()) == 1
    sha, path = out.splitlines()[0].split("\t")
    assert len(sha) == 64 and path == "Chapter 1. Start"


def test_dump_rows_skips_a_missing_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_manifest(monkeypatch, tmp_path)
    (tmp_path / "fake.pdf").unlink()
    assert dump_rows(tmp_path) == []
    assert "missing" in capsys.readouterr().err


def test_load_gold_shape() -> None:
    gold = load_gold()
    assert gold["schema"] == GOLD_SCHEMA
    assert gold["labeler"] == "lane-c-blind"
    assert isinstance(gold["codebook"], str) and gold["codebook"]
    assert set(gold["books"]) == set(_BOOKS)
    for book in gold["books"].values():
        sha = book["sha256"]
        assert isinstance(sha, str) and len(sha) == 64
        assert set(book["labels"].values()) <= set(ROLES)
        assert isinstance(book["doubt"], list)


def test_gold_labels_cover_every_dumped_path(golden_dir: Path) -> None:
    dumped = dump_rows(golden_dir)
    gold = load_gold()
    assert set(gold["books"]) == {book for book, _ in dumped}
    for book, path in dumped:
        assert path in gold["books"][book]["labels"], (book, path)
        assert gold["books"][book]["labels"][path] in ROLES
    assert sum(len(b["labels"]) for b in gold["books"].values()) >= 300


def test_index_reference_from_pdf_parses_and_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = tmp_path / "fake.pdf"
    book.write_bytes(b"not really a pdf")
    reader = _FakeReader(
        ["body only", "osmosis, 31\nINDEX 629\nbuffer, 56"], [_FakeDest("Index", 1)]
    )
    monkeypatch.setattr(
        "corpus_kb.eval.textbook_plan_golden_dump.open_pdf", lambda _: (reader, None)
    )
    reference = index_reference_from_pdf(book)
    assert reference is not None
    assert [entry.key for entry in reference.entries] == ["buffer", "osmosis"]
    assert reference.hygiene["h5_page_headers_dropped"] == 1
    assert reader.closed is True


def test_index_reference_from_pdf_none_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = tmp_path / "fake.pdf"
    book.write_bytes(b"not really a pdf")
    assert index_reference_from_pdf(book) is None
    reader = _FakeReader(["body"], [_FakeDest("Chapter 1. Start", 0)])
    monkeypatch.setattr(
        "corpus_kb.eval.textbook_plan_golden_dump.open_pdf", lambda _: (reader, None)
    )
    assert index_reference_from_pdf(book) is None


def test_gold_file_is_valid_json_with_a_final_newline() -> None:
    raw = GOLD_PATH.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert json.loads(raw)
