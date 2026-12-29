"""Planned textbook ingest: the flag-on branch of the textbook strategy.

With ``textbook.plan_enabled`` the strategy plans the book from its own
outline first, then assembles chunks exactly as the flag-off path does.
The plan only annotates: each block keeps the flag-off text, spans, and
order, and carries its toc path, role, and policy in metadata. Only a
``skip`` block loses its text. The PDFs are generated in-test with
pypdf (no committed fixtures), the same way ``test_textbook_strategy``
builds its books. Every leg skips when the ``[scan]`` extra is absent.
"""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path

import pytest

from corpus_kb.ingestion.base import ChunkPlan, SourceProfile, validate_plan
from corpus_kb.ingestion.strategies.textbook import TextbookStrategy
from corpus_kb.ingestion.strategies.textbook_plan import save_plan

_PAGE_ONE = (
    "Preface\nChapter 1. Intro\n1.1 Themes\n" + "body text " * 400 + "\nSummary\n" + "z" * 3000
)
_INDEX_PAGE = "index only text"


def _minimal_pdf(page_texts: list[str]) -> bytes:
    """A hand-assembled single-font PDF: one text block per page."""
    objects: list[bytes] = []
    count = len(page_texts)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(count))
    font_obj = 3 + 2 * count
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode())
    for i, text in enumerate(page_texts):
        content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {font_obj} 0 R >> >> >>".encode()
        )
        stream = f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream"
        objects.append(stream)
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n".encode()
    )
    return bytes(out)


def _book_pdf(path: Path, *, with_outline: bool) -> Path:
    """Write a three-page book: one teaching page, then two index pages."""
    pytest.importorskip("pypdf")
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(_minimal_pdf([_PAGE_ONE, _INDEX_PAGE, _INDEX_PAGE])))
    writer = PdfWriter()
    writer.append(reader)
    if with_outline:
        writer.add_outline_item(title="Preface", page_number=0)
        chapter = writer.add_outline_item(title="Chapter 1. Intro", page_number=0)
        writer.add_outline_item(title="1.1 Themes", page_number=0, parent=chapter)
        writer.add_outline_item(title="Index", page_number=1)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


@pytest.fixture
def textbook_pdf(tmp_path: Path) -> Path:
    """The outlined book: Preface, Chapter 1. Intro, 1.1 Themes, Index."""
    return _book_pdf(tmp_path / "book.pdf", with_outline=True)


@pytest.fixture
def textbook_pdf_without_bookmarks(tmp_path: Path) -> Path:
    """The same book with no outline at all."""
    return _book_pdf(tmp_path / "book.pdf", with_outline=False)


def build(book: Path, *, plan_enabled: bool, cache_dir: Path | None = None) -> ChunkPlan:
    """Run the strategy's build_chunks on a real pypdf parse of ``book``."""
    cache = cache_dir if cache_dir is not None else book.parent / "cache"
    config: dict[str, object] = {
        "ingestion": {"strategies": {}, "default": "default"},
        "textbook": {
            "min_pages": 1,
            "window_pages": 50,
            "parser": "pypdf",
            "cache_dir": str(cache),
            "plan_enabled": plan_enabled,
        },
    }
    profile = SourceProfile(source_type="textbook", is_file=True, path=str(book), config=config)
    return TextbookStrategy().build_chunks("", book.name, profile)


def test_flag_off_plan_is_none_and_metadata_is_unchanged(textbook_pdf: Path) -> None:
    plan = build(textbook_pdf, plan_enabled=False)
    assert plan.textbook_plan is None and "plan" not in (plan.textbook_summary or {})
    assert {k for c in plan.chunks for k in c.metadata} == {
        "strategy",
        "section",
        "page_start",
        "page_end",
    }


def test_flag_on_chunks_keep_flag_off_text_under_the_path_header(
    textbook_pdf: Path,
) -> None:
    off = build(textbook_pdf, plan_enabled=False)
    on = build(textbook_pdf, plan_enabled=True)
    assert on.document_text == off.document_text
    for on_chunk, off_chunk in zip(on.chunks, off.chunks, strict=True):
        path = on_chunk.metadata.get("toc_path")
        prefix = f"{' > '.join(str(title) for title in path)}\n" if path else ""
        assert on_chunk.text == prefix + off_chunk.text


def test_flag_on_annotates_the_owning_block(textbook_pdf: Path) -> None:
    plan = build(textbook_pdf, plan_enabled=True)
    assert validate_plan(plan) == []
    assert all(c.metadata.get("insight_policy") for c in plan.chunks)
    index_chunk = plan.chunks[-1]
    assert index_chunk.metadata["section_role"] == "index"
    assert index_chunk.metadata["insight_policy"] == "shallow"
    assert index_chunk.metadata["toc_path"] == ["Index"]
    first = plan.chunks[0]
    assert first.metadata["insight_policy"] == "deep"
    assert first.metadata["toc_path"] == ["Chapter 1. Intro", "1.1 Themes"]
    assert first.heading_path == first.metadata["toc_path"]
    pages = (plan.textbook_summary or {}).get("plan", {}).get("pages", {})
    assert pages.get("skip") == 0


def test_flag_on_no_outline_matches_flag_off_chunks(
    textbook_pdf_without_bookmarks: Path,
) -> None:
    book = textbook_pdf_without_bookmarks
    off, on = build(book, plan_enabled=False), build(book, plan_enabled=True)
    assert on.document_text == off.document_text
    for on_chunk, off_chunk in zip(on.chunks, off.chunks, strict=True):
        assert on_chunk.text == "(whole book)\n" + off_chunk.text


def test_flag_on_skips_an_overridden_block(textbook_pdf: Path, tmp_path: Path) -> None:
    first = build(textbook_pdf, plan_enabled=True, cache_dir=tmp_path).textbook_plan
    assert first is not None
    nodes = [
        replace(n, policy="skip", override="skip") if n.path_key == "Index" else n
        for n in first.nodes
    ]
    save_plan(replace(first, nodes=nodes), tmp_path)
    again = build(textbook_pdf, plan_enabled=True, cache_dir=tmp_path)
    assert "index only text" not in again.document_text
    assert all("index only text" not in c.text for c in again.chunks)
    saved = again.textbook_plan
    assert saved is not None
    assert saved.by_path()["Index"].override == "skip"
    assert saved.by_path()["Index"].policy == "skip"
    pages = (again.textbook_summary or {}).get("plan", {}).get("pages", {})
    assert pages.get("skip") == 2


def _bold_pdf(path: Path) -> Path:
    """A one-page book whose body carries one bold-serif term span.

    Hand-assembled like ``_minimal_pdf`` but with two fonts: the plain
    Helvetica body and a ``LiberationSerif,Bold`` run pypdf reports as
    the bold-serif markup the harvest reads.
    """
    pytest.importorskip("pypdf")
    from pypdf import PdfReader, PdfWriter

    content = (
        b"BT /F1 12 Tf 72 720 Td (plain body words) Tj ET "
        b"BT /F2 12 Tf 72 700 Td (Saturated fatty acids) Tj ET"
    )
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /LiberationSerif,Bold >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n".encode()
    )
    path.write_bytes(bytes(out))
    reader = PdfReader(io.BytesIO(bytes(out)))
    writer = PdfWriter()
    writer.append(reader)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def test_a_bold_serif_span_reaches_plan_bold_terms(tmp_path: Path) -> None:
    """The bold-serif span rides the parse into the plan's term list."""
    book = _bold_pdf(tmp_path / "bold.pdf")
    plan = build(book, plan_enabled=True).textbook_plan
    assert plan is not None
    assert plan.bold_terms == ("Saturated fatty acids",)


def test_a_plain_book_keeps_plan_bold_terms_empty(textbook_pdf: Path) -> None:
    """A book with no bold markup plans exactly as develop did."""
    plan = build(textbook_pdf, plan_enabled=True).textbook_plan
    assert plan is not None
    assert plan.bold_terms == ()
