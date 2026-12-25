"""The ``textbook plan`` CLI leg: the tree, --json, --write, and typed exits."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

import corpus_kb.cli.cli_textbook as cli_textbook
from corpus_kb.cli import app
from corpus_kb.ingestion.strategies.textbook_cache import file_sha256
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark

runner = CliRunner()


class FakeBook:
    """A real file on disk with a faked reader behind the command's seam."""

    def __init__(self, tmp_path: Path) -> None:
        self.cache_dir = tmp_path
        self.path = tmp_path / "book.pdf"
        self.path.write_bytes(b"%PDF-1.4 fake book bytes")
        self.sha256 = file_sha256(self.path)
        self.pages = [
            "preface text " * 40,
            "body " * 600,
            "body " * 600,
            "Key Terms\n" + "term definition " * 124,
        ]
        self.marks = [OutlineBookmark("Preface", 1, 0), OutlineBookmark("Chapter 1. Start", 2, 0)]


@pytest.fixture
def fake_book(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeBook:
    book = FakeBook(tmp_path)
    monkeypatch.chdir(tmp_path)

    def reader(_path: Path) -> tuple[str, list[str], list[OutlineBookmark]]:
        return "book", book.pages, book.marks

    monkeypatch.setattr(cli_textbook, "_read_plan_book", reader)
    monkeypatch.setattr(cli_textbook, "_textbook_cache_dir", lambda: tmp_path)
    return book


def test_plan_command_prints_totals_and_tree(fake_book: FakeBook):
    result = runner.invoke(app, ["textbook", "plan", "book.pdf"])
    assert result.exit_code == 0
    assert "textbook plan:" in result.output and "Preface" in result.output


def test_plan_command_json_and_write(fake_book: FakeBook):
    result = runner.invoke(
        app, ["textbook", "plan", "book.pdf", "--json", "--write", "--budget-tokens", "10"]
    )
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert body["schema"] == "textbook-plan/1"
    assert body["totals"]["est_tokens"]["deep"] == 0
    assert (fake_book.cache_dir / "plans" / f"{fake_book.sha256}.json").exists()


def test_plan_command_rejects_a_missing_file():
    result = runner.invoke(app, ["textbook", "plan", "nope.pdf"])
    assert result.exit_code != 0
    assert "ERROR" in result.output


def test_plan_command_policy_aggressive_names_the_table(fake_book: FakeBook):
    result = runner.invoke(
        app, ["textbook", "plan", "book.pdf", "--json", "--policy", "aggressive"]
    )
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert body["policy_name"] == "aggressive"


def test_plan_command_rejects_an_unknown_policy(fake_book: FakeBook):
    result = runner.invoke(app, ["textbook", "plan", "book.pdf", "--policy", "turbo"])
    assert result.exit_code != 0


def test_plan_command_json_carries_review_and_block_rows(fake_book: FakeBook):
    result = runner.invoke(app, ["textbook", "plan", "book.pdf", "--json"])
    body = json.loads(result.output)
    assert body["totals"]["nodes"] == 3
    # One vote per class: the aggregator ties the numbering block to review.
    assert body["totals"]["review_count"] == 1
    paths = [row["path"] for row in body["nodes"]]
    assert paths == ["Preface", "Chapter 1. Start", "Chapter 1. Start / Key Terms"]
    roles = {row["path"]: row["role"] for row in body["nodes"]}
    full = "Chapter 1. Start / Key Terms"
    assert roles[full] == "key_terms" and roles["Chapter 1. Start"] == "concept"
    assert roles["Preface"] == "front_matter"


def test_read_plan_book_reads_pages_and_outline(monkeypatch: pytest.MonkeyPatch):
    from corpus_kb.ingestion.strategies import textbook_pages

    class _Page:
        def __init__(self, text: str | None) -> None:
            self._text = text

        def extract_text(self) -> str | None:
            return self._text

    reader = type("R", (), {"pages": [_Page("a"), _Page(None), _Page("c")], "outline": ["x"]})()
    monkeypatch.setattr(textbook_pages, "open_pdf", lambda _p: (reader, None))
    monkeypatch.setattr(textbook_pages, "read_outline", lambda _r: [OutlineBookmark("Ch 1", 1, 0)])
    title, texts, marks = cli_textbook._read_plan_book(Path("book.pdf"))
    assert title == "book"
    assert texts == ["a", "", "c"]
    assert marks[0].title == "Ch 1"


def test_read_plan_book_reports_a_missing_extra(monkeypatch: pytest.MonkeyPatch):
    from corpus_kb.ingestion.strategies import textbook_pages

    monkeypatch.setattr(
        textbook_pages, "open_pdf", lambda _p: (None, "the optional 'scan' extra is missing")
    )
    with pytest.raises(Exception) as excinfo:
        cli_textbook._read_plan_book(Path("book.pdf"))
    assert "[scan]" in str(excinfo.value)


def test_read_plan_book_reports_an_unreadable_pdf(monkeypatch: pytest.MonkeyPatch):
    from corpus_kb.ingestion.strategies import textbook_pages

    monkeypatch.setattr(
        textbook_pages, "open_pdf", lambda _p: (None, "the file did not open as a PDF")
    )
    with pytest.raises(Exception) as excinfo:
        cli_textbook._read_plan_book(Path("book.pdf"))
    assert "did not open" in str(excinfo.value)
