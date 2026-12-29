"""Textbook strategy: detection, page gate, windows, degrade, cache wiring.

The Docling leg runs against a fake converter double (same shapes:
``convert -> document.iterate_items`` with labeled, provenance-stamped
items), so windowing, the seam, and cache wiring test without the
``[docling]`` extra. Tests that exercise the direct converter call set
``window_subprocess: false``; tests for the child-process path patch the
wrapper seam (``parse_window_in_subprocess``) and never start a real
child. PDFs for the pypdf legs are generated in-test with pypdf — small
and deterministic, no committed fixtures. Every test that needs pypdf
skips when the ``[scan]`` extra is absent (CI installs neither extra);
one real-Docling leg skips without ``[docling]``. No test reaches the
network or downloads models.
"""

from __future__ import annotations

import io
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from test_ingest_integrity import _FakePool, _LockConn

from corpus_kb.ingestion.base import (
    DETECT_ADOPT_CONFIDENCE,
    ChunkPlan,
    PlannedChunk,
    SourceProfile,
    validate_plan,
)
from corpus_kb.ingestion.registry import resolve_strategy, strategy_names
from corpus_kb.ingestion.strategies.textbook import TEXTBOOK_STRATEGY_NAME, TextbookStrategy
from corpus_kb.ingestion.strategies.textbook_cache import (
    CacheKey,
    file_sha256,
    load_window_cache,
    save_window_cache,
)
from corpus_kb.ingestion.strategies.textbook_outcomes import WindowOutcome, summarize
from corpus_kb.ingestion.strategies.textbook_pages import PageItem, WindowRecord, open_pdf
from corpus_kb.ingestion.strategies.textbook_settings import settings_from
from corpus_kb.utils.models import Chunk

_PAGES_TARGET = "corpus_kb.ingestion.strategies.textbook_windows.load_docling_converter"
_DEFAULT_TARGET = "corpus_kb.ingestion.strategies.textbook.DefaultStrategy"
_SUBPROCESS_TARGET = "corpus_kb.ingestion.strategies.textbook_windows.parse_window_in_subprocess"
# Subprocess mode gates on the module spec (the parent never imports
# docling), so the child-path tests patch this seam, not the loader.
_SPEC_TARGET = "corpus_kb.ingestion.strategies.textbook_windows.find_spec"
# The paddle challenger's seams: the dispatch table in textbook.py points
# at the textbook_paddle module, so its patches target that namespace.
_PADDLE_MODEL_TARGET = "corpus_kb.ingestion.strategies.textbook_paddle.load_paddle_model"
_PADDLE_PARSE_TARGET = "corpus_kb.ingestion.strategies.textbook_paddle.parse_window_paddle"
_PADDLE_SPEC_TARGET = "corpus_kb.ingestion.strategies.textbook_paddle.find_spec"
_PADDLE_SUB_TARGET = "corpus_kb.ingestion.strategies.textbook_paddle.parse_window_in_subprocess"


def _patch_docling_present(monkeypatch: pytest.MonkeyPatch, present: bool) -> None:
    monkeypatch.setattr(
        _SPEC_TARGET, lambda name: object() if present and name == "docling" else None
    )


_CFG: dict[str, object] = {"ingestion": {"strategies": {}, "default": "default"}}


def _profile(path: str, config: dict[str, object] | None = None) -> SourceProfile:
    return SourceProfile(source_type="textbook", is_file=True, path=path, config=config or _CFG)


def _config(
    min_pages: int, window_pages: int, cache_dir: str, parser: str = "docling", **extra: object
) -> dict:
    return {
        "ingestion": {"strategies": {}, "default": "default"},
        "textbook": {
            "min_pages": min_pages,
            "window_pages": window_pages,
            "parser": parser,
            "cache_dir": cache_dir,
            **extra,
        },
    }


class _StubDefault:
    """DefaultStrategy double: the fallback contract needs no real parse."""

    def build_chunks(self, raw: str, filename: str, profile: SourceProfile) -> ChunkPlan:
        return ChunkPlan(
            strategy="default",
            chunks=[PlannedChunk(text="default chunk", index=0)],
            document_text="default chunk",
        )


# ---------------------------------------------------------------------------
# Minimal PDF generation (pypdf writer; no committed fixtures)
# ---------------------------------------------------------------------------


def _minimal_pdf(page_texts: list[str]) -> bytes:
    """A hand-assembled single-font PDF: one text line per page."""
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


def _write_pdf(
    path: Path, texts: list[str], bookmarks: list[tuple[str, int]] | None = None
) -> Path:
    """Write a small PDF; bookmarks are (title, 0-based page index) pairs."""
    pytest.importorskip("pypdf")
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(_minimal_pdf(texts)))
    writer = PdfWriter()
    writer.append(reader)
    for title, page_index in bookmarks or []:
        writer.add_outline_item(title=title, page_number=page_index)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


# ---------------------------------------------------------------------------
# Fake docling converter (the [docling] seam, no extra installed)
# ---------------------------------------------------------------------------


class _Prov:
    def __init__(self, page_no: int) -> None:
        self.page_no = page_no


class _Node:
    def __init__(self, label: str, text: str, page: int) -> None:
        self.label = label
        self.text = text
        self.prov = [_Prov(page)]


class _Document:
    def __init__(self, items: list[_Node]) -> None:
        self.items = items

    def iterate_items(self) -> list[tuple[_Node, float]]:
        return [(item, 0.0) for item in self.items]


class _Result:
    def __init__(self, items: list[_Node]) -> None:
        self.document = _Document(items)


class _FakeConverter:
    """DocumentConverter double fed from a page -> nodes map."""

    def __init__(self, pages: dict[int, list[_Node]]) -> None:
        self._pages = pages
        self.calls: list[tuple[int, int]] = []

    def convert(self, source: str, page_range: tuple[int, int] | None = None) -> _Result:
        assert page_range is not None and page_range[0] >= 1
        start, end = page_range
        self.calls.append((start, end))
        nodes = [node for page in range(start, end + 1) for node in self._pages.get(page, [])]
        return _Result(nodes)


def _fake_loader(pages: dict[int, list[_Node]]) -> Callable[[], _FakeConverter]:
    converter = _FakeConverter(pages)
    return lambda: converter


def _six_page_nodes() -> dict[int, list[_Node]]:
    """Page 1 opens headerless (the bare-citation leg); two chapters follow."""
    body = "prose body " * 260  # ~2900 chars: one page near half the budget
    return {
        1: [_Node("text", "lead " * 200, 1)],  # no header: 1000 chars, one chunk alone
        2: [
            _Node("section_header", "Chapter One", 2),
            _Node("text", "intro body", 2),
            _Node("text", body, 2),
        ],
        3: [_Node("text", body, 3)],
        4: [_Node("section_header", "Chapter Two", 4), _Node("text", "new body", 4)],
        5: [_Node("text", body, 5)],
        6: [_Node("text", body, 6)],
    }


# ---------------------------------------------------------------------------
# Detection and registration
# ---------------------------------------------------------------------------


def test_detect_claims_pdf_suffix_only() -> None:
    result = TextbookStrategy().detect("text", "Big.Book.pdf", "")
    assert result.confidence >= DETECT_ADOPT_CONFIDENCE
    assert result.reason == "pdf-suffix"
    assert TextbookStrategy().detect("text", "notes.txt", "word " * 99).confidence == 0.0


def test_detect_hint_bumps_confidence() -> None:
    hinted = TextbookStrategy().detect(TEXTBOOK_STRATEGY_NAME, "book.pdf", "")
    plain = TextbookStrategy().detect("text", "book.pdf", "")
    assert hinted.confidence > plain.confidence


def test_strategy_is_registered_and_claims_pdfs() -> None:
    assert TEXTBOOK_STRATEGY_NAME in strategy_names()
    resolution = resolve_strategy("text", "book.pdf", "", _CFG)
    assert resolution.strategy.name == TEXTBOOK_STRATEGY_NAME
    assert resolution.basis == "detection"


def test_non_file_source_is_empty_but_conformant() -> None:
    plan = TextbookStrategy().build_chunks("raw", "x.pdf", SourceProfile("textbook", False, "x"))
    assert plan.chunks == []
    assert plan.empty_reason == "textbook parsing requires a file source"
    assert validate_plan(plan) == []


# ---------------------------------------------------------------------------
# min_pages gate and the default-plan fallback (stubbed default)
# ---------------------------------------------------------------------------


def test_below_min_pages_falls_back_to_default_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_DEFAULT_TARGET, _StubDefault)
    path = _write_pdf(tmp_path / "small.pdf", ["one", "two", "three"])
    plan = TextbookStrategy().build_chunks("", "small.pdf", _profile(str(path), _CFG))
    assert plan.strategy == TEXTBOOK_STRATEGY_NAME
    assert [chunk.text for chunk in plan.chunks] == ["default chunk"]
    assert any("below the 120 page minimum" in warning for warning in plan.warnings)
    assert validate_plan(plan) == []


def test_min_pages_gate_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_DEFAULT_TARGET, _StubDefault)
    path = _write_pdf(tmp_path / "edge.pdf", ["alpha body", "beta body"])
    below = TextbookStrategy().build_chunks(
        "", "edge.pdf", _profile(str(path), _config(3, 50, str(tmp_path / "c1"), "pypdf"))
    )
    assert [chunk.text for chunk in below.chunks] == ["default chunk"]
    assert any("below the 3 page minimum" in warning for warning in below.warnings)
    at_gate = TextbookStrategy().build_chunks(
        "", "edge.pdf", _profile(str(path), _config(2, 50, str(tmp_path / "c2"), "pypdf"))
    )
    assert at_gate.chunks
    assert all("below the" not in warning for warning in at_gate.warnings)
    assert all(chunk.metadata["page_start"] >= 1 for chunk in at_gate.chunks)


def test_unopenable_file_falls_back_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_DEFAULT_TARGET, _StubDefault)
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"not a pdf at all")
    plan = TextbookStrategy().build_chunks("", "broken.pdf", _profile(str(path), _CFG))
    assert [chunk.text for chunk in plan.chunks] == ["default chunk"]
    assert any("did not open as a PDF" in warning for warning in plan.warnings)
    assert validate_plan(plan) == []


# ---------------------------------------------------------------------------
# pypdf windows: page metadata and outline enrichment
# ---------------------------------------------------------------------------


def test_pypdf_windows_carry_page_metadata(tmp_path: Path) -> None:
    path = _write_pdf(tmp_path / "book.pdf", [f"page {n} text" for n in range(1, 6)])
    config = _config(1, 2, str(tmp_path / "cache"), "pypdf")
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert len(plan.chunks) == 1  # one small section: all pages carry it
    chunk = plan.chunks[0]
    assert validate_plan(plan) == []
    assert chunk.metadata == {
        "strategy": TEXTBOOK_STRATEGY_NAME,
        "section": None,
        "page_start": 1,
        "page_end": 5,
    }
    assert plan.document_text[chunk.source_start_char : chunk.source_end_char] == chunk.text


def test_outline_bookmarks_fill_sections_on_a_real_pdf(tmp_path: Path) -> None:
    body = "sentence body text " * 260
    path = _write_pdf(
        tmp_path / "outlined.pdf",
        [body, body, body, body],
        bookmarks=[("Part One", 0), ("Part Two", 2)],
    )
    config = _config(1, 4, str(tmp_path / "cache"), "pypdf")
    plan = TextbookStrategy().build_chunks("", "outlined.pdf", _profile(str(path), config))
    assert validate_plan(plan) == []
    sections = {chunk.metadata["section"] for chunk in plan.chunks}
    assert sections == {"Part One", "Part Two"}
    part_two = [chunk for chunk in plan.chunks if chunk.metadata["section"] == "Part Two"]
    assert part_two and part_two[0].metadata["page_start"] == 3


# ---------------------------------------------------------------------------
# Docling windows through the fake converter: windows, seam, cache
# ---------------------------------------------------------------------------


def test_docling_windows_seam_and_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)
    config = _config(1, 4, str(tmp_path / "cache"), window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert loader().calls == [(1, 4), (5, 6)]
    assert validate_plan(plan) == []
    chapters = {chunk.metadata["section"] for chunk in plan.chunks}
    assert chapters == {None, "Chapter One", "Chapter Two"}  # page 1 is headerless
    seam = [chunk for chunk in plan.chunks if chunk.metadata["section"] == "Chapter One"]
    assert seam and seam[0].metadata["page_end"] == 3  # the carried page
    assert all(1 <= c.metadata["page_start"] <= c.metadata["page_end"] <= 6 for c in plan.chunks)


def test_window_parse_dedupes_a_repeated_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)

    class _Bleeding(_FakeConverter):
        """Window 1 bleeds the next page's text (a parser overlap artifact)."""

        def convert(self, source: str, page_range: tuple[int, int] | None = None) -> _Result:
            result = super().convert(source, page_range)
            if page_range == (1, 4):
                return _Result([*result.document.items, _Node("text", "page five prose", 5)])
            return result

    pages = _six_page_nodes()
    pages[5] = [_Node("text", "marker-five " + pages[5][0].text, 5)]
    converter = _Bleeding(pages)
    monkeypatch.setattr(_PAGES_TARGET, lambda: converter)
    config = _config(1, 4, str(tmp_path / "cache"), window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    texts = [chunk.text for chunk in plan.chunks]
    assert sum(text.count("page five prose") for text in texts) == 1
    assert not any("marker-five" in text for text in texts)  # first window wins


def test_cache_hits_skip_second_parse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)
    cache_dir = tmp_path / "cache"
    config = _config(1, 4, str(cache_dir), window_subprocess=False)
    first = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert len(list(cache_dir.glob("docling-*.json"))) == 2

    def _boom() -> object:
        raise AssertionError("must use the cache")

    monkeypatch.setattr(_PAGES_TARGET, _boom)
    second = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert [chunk.text for chunk in second.chunks] == [chunk.text for chunk in first.chunks]


def test_cache_invalidates_when_the_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    monkeypatch.setattr(_PAGES_TARGET, _fake_loader(_six_page_nodes()))
    config = _config(1, 4, str(tmp_path / "cache"), window_subprocess=False)
    TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    _write_pdf(path, ["changed body"] * 6)  # same page count, different bytes
    fresh = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, fresh)
    TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert len(fresh().calls) == 2  # the changed hash re-parsed both windows


def test_degrade_without_docling_extra_warns_and_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", [f"body {n}" for n in range(1, 5)])
    monkeypatch.setattr(_PAGES_TARGET, lambda: None)
    _patch_docling_present(monkeypatch, present=False)  # subprocess mode reads the spec
    config = _config(1, 2, str(tmp_path / "cache"))
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert any("'docling' extra" in warning for warning in plan.warnings)
    assert plan.chunks
    assert validate_plan(plan) == []
    assert all(chunk.metadata["page_end"] >= chunk.metadata["page_start"] for chunk in plan.chunks)


def test_failed_convert_window_falls_back_to_pypdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["alpha body", "beta body"])

    class _HalfBroken(_FakeConverter):
        def convert(self, source: str, page_range: tuple[int, int] | None = None) -> _Result:
            assert page_range is not None
            if page_range[0] > 1:
                raise RuntimeError("docling exploded")
            return super().convert(source, page_range)

    pages = {1: [_Node("section_header", "Chapter One", 1), _Node("text", "alpha body", 1)]}
    converter = _HalfBroken(pages)
    monkeypatch.setattr(_PAGES_TARGET, lambda: converter)
    config = _config(1, 1, str(tmp_path / "cache"), window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert any("docling failed on pages 2 to 2" in warning for warning in plan.warnings)
    assert validate_plan(plan) == []
    assert any("beta body" in chunk.text for chunk in plan.chunks)


def test_unknown_parser_setting_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_PAGES_TARGET, lambda: None)  # keep the test hermetic
    _patch_docling_present(monkeypatch, present=False)  # subprocess mode reads the spec
    path = _write_pdf(tmp_path / "book.pdf", ["body"])
    config = _config(1, 50, str(tmp_path / "cache"), parser="ocr9000")
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert any("unknown textbook.parser 'ocr9000'" in warning for warning in plan.warnings)
    assert plan.chunks


# ---------------------------------------------------------------------------
# Child-process windows (issue #219): the wrapper seam, patched, never real
# ---------------------------------------------------------------------------


def test_subprocess_crash_falls_back_and_caches_under_pypdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", [f"body {n}" for n in range(1, 5)])
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)
    _patch_docling_present(monkeypatch, present=True)  # the spec gate passes; the child fails
    monkeypatch.setattr(
        _SUBPROCESS_TARGET,
        lambda pdf, parser, start, end, timeout_s, structured=False, worker=None: None,
    )
    cache_dir = tmp_path / "cache"
    config = _config(1, 2, str(cache_dir))
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert any("crashed or timed out in the child process" in warning for warning in plan.warnings)
    assert loader().calls == []  # the direct converter call never ran
    assert plan.chunks
    assert validate_plan(plan) == []
    assert list(cache_dir.glob("pypdf-*.json"))  # the fallback caches under pypdf
    assert not list(cache_dir.glob("docling-*.json"))


def test_subprocess_payload_feeds_the_docling_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)
    _patch_docling_present(monkeypatch, present=True)  # the spec gate passes

    def _wrapper(
        pdf: Path,
        parser: str,
        start: int,
        end: int,
        timeout_s: float,
        structured: bool = False,
        worker: object | None = None,
    ) -> list[PageItem]:
        assert parser == "docling"  # the dispatch names the child target
        del pdf, timeout_s, structured, worker
        return [PageItem(page, "text", f"shipped page {page}") for page in range(start, end + 1)]

    monkeypatch.setattr(_SUBPROCESS_TARGET, _wrapper)
    cache_dir = tmp_path / "cache"
    config = _config(1, 4, str(cache_dir))
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert loader().calls == []
    assert list(cache_dir.glob("docling-*.json"))
    assert not list(cache_dir.glob("pypdf-*.json"))
    assert any("shipped page 2" in chunk.text for chunk in plan.chunks)


def test_subprocess_off_uses_the_direct_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)

    def _must_not_spawn(*args: object) -> object:
        raise AssertionError("window_subprocess false must parse in-process")

    monkeypatch.setattr(_SUBPROCESS_TARGET, _must_not_spawn)
    config = _config(1, 4, str(tmp_path / "cache"), window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert loader().calls == [(1, 4), (5, 6)]
    assert validate_plan(plan) == []


def test_cache_cap_prunes_before_parsing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    monkeypatch.setattr(_PAGES_TARGET, _fake_loader(_six_page_nodes()))
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    stale = cache_dir / "docling-aaaaaaaaaaaaaaaa-w0999.json"
    stale.write_bytes(b"x" * (2 * 1024 * 1024))
    os.utime(stale, (1000.0, 1000.0))  # ancient: the first file to evict
    config = _config(1, 4, str(cache_dir), cache_max_mb=1, window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert not stale.exists()  # the over-cap stale record went first
    assert list(cache_dir.glob("docling-*.json"))  # fresh windows still cached
    assert plan.chunks


# ---------------------------------------------------------------------------
# Error injection: the three documented swallow sites (issue 235). Bookmarks
# and page text are best-effort enrichment over a real PDF parse, so a
# failure there drops that piece and never fails the parse. Fakes only: no
# extra installed in CI.
# ---------------------------------------------------------------------------


class _OutlineEntry:
    def __init__(self, title: str, broken: bool = False) -> None:
        self.title = title
        self.broken = broken


def test_a_broken_bookmark_destination_drops_only_that_bookmark() -> None:
    """Injection at get_destination_page_number: one bad destination is skipped."""
    from corpus_kb.ingestion.strategies.textbook_pages import read_outline

    class _Reader:
        def __init__(self) -> None:
            self.outline = [_OutlineEntry("Bad", broken=True), _OutlineEntry("Good")]

        def get_destination_page_number(self, entry: _OutlineEntry) -> int:
            if entry.broken:
                raise ValueError("broken destination")
            return 4

    assert [(b.title, b.page, b.level) for b in read_outline(_Reader())] == [("Good", 5, 0)]


def test_a_failing_outline_read_returns_the_empty_sentinel() -> None:
    """Injection at the outline property: an unreadable outline yields no bookmarks."""
    from corpus_kb.ingestion.strategies.textbook_pages import read_outline

    class _Reader:
        @property
        def outline(self) -> list[object]:
            raise ValueError("malformed outline")

    assert read_outline(_Reader()) == []


class _ExtractPage:
    def __init__(self, text: str, broken: bool = False) -> None:
        self.text = text
        self.broken = broken

    def extract_text(self, visitor_text: object = None) -> str:
        del visitor_text
        if self.broken:
            raise OSError("font table blew up")
        return self.text


def test_a_failing_page_extraction_warns_and_keeps_the_rest() -> None:
    """Injection at extract_text: the bad page warns once; its neighbors parse."""
    from corpus_kb.ingestion.strategies.textbook_pages import parse_window_pypdf

    class _Reader:
        def __init__(self) -> None:
            self.pages = [
                _ExtractPage("first"),
                _ExtractPage("bad", broken=True),
                _ExtractPage("third"),
            ]

    warnings: list[str] = []
    items = parse_window_pypdf(_Reader(), 1, 3, warnings)
    assert [(item.page, item.text) for item in items] == [(1, "first"), (3, "third")]
    assert warnings == ["pages 2 did not extract; skipped"]
    assert all(item.bold_terms == () for item in items)


# pypdf bold-serif spans: the book's own emphasis becomes candidate terms
# ---------------------------------------------------------------------------


SERIF_BOLD = "/LiberationSerif,Bold"
SERIF_PLAIN = "/LiberationSerif"
SANS_BOLD = "/LiberationSans,Bold"


class _BoldFontPage:
    """A pypdf page double: replays ``(font, text)`` fragments to the visitor."""

    def __init__(self, body: str, fragments: list[tuple[str, str]] | None = None) -> None:
        self.body = body
        self.fragments = fragments or []

    def extract_text(self, visitor_text: object = None) -> str:
        if callable(visitor_text):
            for font, text in self.fragments:
                visitor_text(text, None, None, {"/BaseFont": font}, 12.0)
        return self.body


def _bold_reader(pages: list[_BoldFontPage]) -> object:
    """A reader double holding only the ``pages`` seam."""

    class _Reader:
        def __init__(self) -> None:
            self.pages = pages

    return _Reader()


def test_bold_fragments_reassemble_into_term_spans() -> None:
    """Consecutive bold fragments join; a non-bold fragment ends the span."""
    from corpus_kb.ingestion.strategies.textbook_pages import parse_window_pypdf

    page = _BoldFontPage(
        "plain words Saturated fatty acids and unsaturated fatty acid.",
        [
            (SERIF_PLAIN, "plain words "),
            (SERIF_BOLD, " Saturated"),
            (SERIF_BOLD, " fatty acids"),
            (SERIF_PLAIN, " and "),
            (SERIF_BOLD, " unsaturated fatty acid"),
            (SERIF_PLAIN, "."),
        ],
    )
    items = parse_window_pypdf(_bold_reader([page]), 1, 1, [])
    assert items[0].bold_terms == ("Saturated fatty acids", "unsaturated fatty acid")
    assert "Saturated" in items[0].text


def test_bold_term_filters_drop_non_terms() -> None:
    """Short, labeled, and punctuated spans never become terms."""
    from corpus_kb.ingestion.strategies.textbook_pages import parse_window_pypdf

    page = _BoldFontPage(
        "body text",
        [
            (SERIF_BOLD, "AT"),
            (SERIF_PLAIN, " "),
            (SERIF_BOLD, "figure caption"),
            (SERIF_PLAIN, " "),
            (SERIF_BOLD, "Section review"),
            (SERIF_PLAIN, " "),
            (SERIF_BOLD, "ATP synthase"),
            (SERIF_PLAIN, " "),
            (SERIF_BOLD, "very, punctuated"),
        ],
    )
    items = parse_window_pypdf(_bold_reader([page]), 1, 1, [])
    assert items[0].bold_terms == ("ATP synthase",)


def test_bold_terms_dedup_by_casefold_per_page() -> None:
    """The first spelling wins; a later casefold twin drops."""
    from corpus_kb.ingestion.strategies.textbook_pages import parse_window_pypdf

    page = _BoldFontPage(
        "body text",
        [(SERIF_BOLD, "Osmosis"), (SERIF_PLAIN, " gap "), (SERIF_BOLD, "OSMOSIS")],
    )
    items = parse_window_pypdf(_bold_reader([page]), 1, 1, [])
    assert items[0].bold_terms == ("Osmosis",)


def test_sans_bold_fragments_never_count_as_terms() -> None:
    """Sans-bold text is figure-label markup, never a term span."""
    from corpus_kb.ingestion.strategies.textbook_pages import parse_window_pypdf

    page = _BoldFontPage("body text", [(SANS_BOLD, "Figure 2.19"), (SERIF_BOLD, "homeostasis")])
    items = parse_window_pypdf(_bold_reader([page]), 1, 1, [])
    assert items[0].bold_terms == ("homeostasis",)


def test_a_book_without_bold_fonts_yields_empty_terms() -> None:
    """No bold fragments means ``bold_terms`` stays empty: honest degrade."""
    from corpus_kb.ingestion.strategies.textbook_pages import parse_window_pypdf

    page = _BoldFontPage("plain body only", [(SERIF_PLAIN, "plain body only")])
    items = parse_window_pypdf(_bold_reader([page]), 1, 1, [])
    assert items[0].bold_terms == ()


# structured_output flag: the rich parse caches under its own tag
# ---------------------------------------------------------------------------


class _RichBox:
    l, t, r, b = 1.0, 2.0, 3.0, 4.0  # noqa: E741 — docling's attribute names


class _RichProv:
    def __init__(self, page: int) -> None:
        self.page_no = page
        self.bbox = _RichBox()


class _RichNode:
    def __init__(self, label: str, text: str, page: int, markdown: str | None = None) -> None:
        self.label = label
        self.text = text
        self.prov = [_RichProv(page)]
        self._markdown = markdown

    def export_to_markdown(self, doc: object = None) -> str:
        del doc
        assert self._markdown is not None
        return self._markdown


class _RichDocument:
    def __init__(self, items: list[_RichNode]) -> None:
        self.items = items

    def iterate_items(self) -> list[tuple[_RichNode, int]]:
        return [(item, 1) for item in self.items]


class _RichResult:
    def __init__(self, items: list[_RichNode]) -> None:
        self.document = _RichDocument(items)


class _RichConverter:
    """Converter double serving one rich node set per page."""

    def __init__(self, pages: dict[int, list[_RichNode]]) -> None:
        self._pages = pages
        self.calls: list[tuple[int, int]] = []

    def convert(self, source: str, page_range: tuple[int, int] | None = None) -> _RichResult:
        assert page_range is not None and page_range[0] >= 1
        start, end = page_range
        self.calls.append((start, end))
        nodes = [node for page in range(start, end + 1) for node in self._pages.get(page, [])]
        return _RichResult(nodes)


def _rich_pages() -> dict[int, list[_RichNode]]:
    body = "prose body " * 260  # ~2900 chars: one page near half the budget
    return {
        1: [_RichNode("section_header", "Chapter One", 1), _RichNode("text", "intro body", 1)],
        2: [_RichNode("text", body, 2)],
        3: [_RichNode("text", body, 3)],
        4: [_RichNode("section_header", "Chapter Two", 4), _RichNode("table", "", 4, "| a |")],
        5: [_RichNode("text", body, 5)],
        6: [_RichNode("text", body, 6)],
    }


def test_structured_flag_caches_under_the_rich_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    converter = _RichConverter(_rich_pages())
    monkeypatch.setattr(_PAGES_TARGET, lambda: converter)
    cache_dir = tmp_path / "cache"
    config = _config(1, 4, str(cache_dir), window_subprocess=False, structured_output=True)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert len(list(cache_dir.glob("docling-v2-rich-*.json"))) == 2
    assert not list(cache_dir.glob("pypdf-*.json"))
    assert plan.textbook_summary is not None and plan.textbook_summary["parser"] == "docling"
    assert any("| a |" in chunk.text for chunk in plan.chunks)  # the table reached the chunks

    def _boom() -> object:
        raise AssertionError("must use the rich cache")

    monkeypatch.setattr(_PAGES_TARGET, _boom)
    again = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert [chunk.text for chunk in again.chunks] == [chunk.text for chunk in plan.chunks]
    assert any("| a |" in chunk.text for chunk in again.chunks)  # rich fields survived the cache


def test_flag_off_keeps_plain_tag_and_plain_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    converter = _RichConverter(_rich_pages())
    monkeypatch.setattr(_PAGES_TARGET, lambda: converter)
    cache_dir = tmp_path / "cache"
    config = _config(1, 4, str(cache_dir), window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert len(list(cache_dir.glob("docling-v2-*.json"))) == 2  # the plain tag
    assert not list(cache_dir.glob("docling-v2-rich-*.json"))
    assert all("| a |" not in chunk.text for chunk in plan.chunks)  # no table markdown
    assert plan.textbook_summary is not None and plan.textbook_summary["parser"] == "docling"


def test_structured_subprocess_window_ships_and_caches_rich(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)
    _patch_docling_present(monkeypatch, present=True)
    seen: dict[str, object] = {}

    def _wrapper(
        pdf: Path,
        parser: str,
        start: int,
        end: int,
        timeout_s: float,
        structured: bool = False,
        worker: object | None = None,
    ) -> list[PageItem]:
        del worker
        seen["structured"] = structured
        seen["parser"] = parser
        return [
            PageItem(page, "table", "| t |", table_markdown="| t |", level=2)
            for page in range(start, end + 1)
        ]

    monkeypatch.setattr(_SUBPROCESS_TARGET, _wrapper)
    cache_dir = tmp_path / "cache"
    config = _config(1, 4, str(cache_dir), structured_output=True)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert seen["structured"] is True  # the flag traveled to the child call
    assert seen["parser"] == "docling"
    assert list(cache_dir.glob("docling-v2-rich-*.json"))  # cached under the rich tag
    assert any("| t |" in chunk.text for chunk in plan.chunks)


# ---------------------------------------------------------------------------
# paddle-vl challenger: dispatch, cache tag, degrade paths (all fakes)
# ---------------------------------------------------------------------------


def test_paddle_windows_parse_and_cache_under_their_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    monkeypatch.setattr(_PADDLE_MODEL_TARGET, lambda: object())  # sentinel model state
    seen: list[tuple[int, int]] = []

    def _parse_window(
        state: object,
        pdf: Path,
        start: int,
        end: int,
        warnings: list[str],
        structured: bool = False,
    ) -> list[PageItem]:
        del state, pdf, warnings, structured
        seen.append((start, end))
        return [PageItem(page, "text", f"paddle page {page}") for page in range(start, end + 1)]

    monkeypatch.setattr(_PADDLE_PARSE_TARGET, _parse_window)
    cache_dir = tmp_path / "cache"
    config = _config(1, 4, str(cache_dir), parser="paddle-vl", window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert seen == [(1, 4), (5, 6)]
    assert list(cache_dir.glob("paddle-vl-v1-*.json"))
    assert any("paddle page 2" in chunk.text for chunk in plan.chunks)
    assert plan.textbook_summary is not None
    assert plan.textbook_summary["parser"] == "paddle-vl"
    assert validate_plan(plan) == []


def test_paddle_structured_flag_keeps_the_plain_cache_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    monkeypatch.setattr(_PADDLE_MODEL_TARGET, lambda: object())

    def _parse_window(
        state: object,
        pdf: Path,
        start: int,
        end: int,
        warnings: list[str],
        structured: bool = False,
    ) -> list[PageItem]:
        del state, pdf, warnings, structured
        return [PageItem(page, "text", "paddle body") for page in range(start, end + 1)]

    monkeypatch.setattr(_PADDLE_PARSE_TARGET, _parse_window)
    cache_dir = tmp_path / "cache"
    config = _config(
        1, 4, str(cache_dir), parser="paddle-vl", window_subprocess=False, structured_output=True
    )
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert list(cache_dir.glob("paddle-vl-v1-*.json"))
    assert not list(cache_dir.glob("paddle-vl-v1-rich-*.json"))
    assert plan.chunks


def test_paddle_missing_extra_degrades_to_pypdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", [f"body {n}" for n in range(1, 5)])
    monkeypatch.setattr(_PADDLE_SPEC_TARGET, lambda name: None)  # the spec gate fails
    config = _config(1, 2, str(tmp_path / "cache"), parser="paddle-vl")  # subprocess default on
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert any("'ocr-vl' extra" in warning for warning in plan.warnings)
    assert plan.chunks
    assert validate_plan(plan) == []


def test_paddle_degraded_second_run_serves_the_pypdf_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", [f"body {n}" for n in range(1, 5)])
    monkeypatch.setattr(_PADDLE_SPEC_TARGET, lambda name: None)  # the extra is absent
    config = _config(1, 2, str(tmp_path / "cache"), parser="paddle-vl")
    first = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert list((tmp_path / "cache").glob("pypdf-*.json"))

    def _must_not_parse(*args: object) -> list[PageItem]:
        raise AssertionError("the second degraded run must use the pypdf cache")

    monkeypatch.setattr(
        "corpus_kb.ingestion.strategies.textbook.parse_window_pypdf", _must_not_parse
    )
    second = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert [chunk.text for chunk in second.chunks] == [chunk.text for chunk in first.chunks]
    assert second.chunks


def test_paddle_child_crash_falls_back_and_caches_under_pypdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", [f"body {n}" for n in range(1, 5)])
    monkeypatch.setattr(_PADDLE_SPEC_TARGET, lambda name: object())  # the spec gate passes
    monkeypatch.setattr(
        _PADDLE_SUB_TARGET,
        lambda pdf, parser, start, end, timeout_s, structured=False: None,
    )
    cache_dir = tmp_path / "cache"
    config = _config(1, 2, str(cache_dir), parser="paddle-vl")
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert any("crashed or timed out" in warning for warning in plan.warnings)
    assert list(cache_dir.glob("pypdf-*.json"))
    assert not list(cache_dir.glob("paddle-vl-*.json"))
    assert plan.chunks


# ---------------------------------------------------------------------------
# Real legs (skip when the extra is absent — CI installs neither)
# ---------------------------------------------------------------------------


def test_real_pypdf_open_and_outline_probe(tmp_path: Path) -> None:
    pytest.importorskip("pypdf")
    from corpus_kb.ingestion.strategies.textbook_pages import open_pdf, read_outline

    path = _write_pdf(
        tmp_path / "real.pdf", ["a", "b", "c"], bookmarks=[("Start", 0), ("Later", 2)]
    )
    reader, note = open_pdf(path)
    assert reader is not None and note is None
    assert len(reader.pages) == 3
    assert [(b.title, b.page) for b in read_outline(reader)] == [("Start", 1), ("Later", 3)]


def test_real_docling_leg(tmp_path: Path) -> None:
    pytest.importorskip("docling")
    path = _write_pdf(tmp_path / "real.pdf", ["plain body text", "more plain body text"])
    config = _config(1, 1, str(tmp_path / "cache"))
    plan = TextbookStrategy().build_chunks("", "real.pdf", _profile(str(path), config))
    assert plan.chunks
    assert validate_plan(plan) == []


def test_settings_helper_matches_config_block() -> None:
    assert settings_from({"textbook": {"min_pages": 5}}).min_pages == 5
    assert settings_from(None).window_pages == 50
    assert settings_from({"textbook": {"citations": True}}).citations is True
    assert settings_from(None).citations is False


def test_worker_idle_ttl_setting_reads_number_and_defaults() -> None:
    """The idle TTL reads a positive number; other shapes keep 600.0."""
    assert settings_from({"textbook": {"worker_idle_ttl_s": 30.0}}).worker_idle_ttl_s == 30.0
    assert settings_from({"textbook": {"worker_idle_ttl_s": 45}}).worker_idle_ttl_s == 45.0
    assert settings_from(None).worker_idle_ttl_s == 600.0
    assert settings_from({"textbook": {"worker_idle_ttl_s": 0}}).worker_idle_ttl_s == 600.0
    assert settings_from({"textbook": {"worker_idle_ttl_s": "soon"}}).worker_idle_ttl_s == 600.0
    assert settings_from(None).worker_policy().idle_ttl_s == 600.0


def test_citations_flag_reaches_built_chunks_and_flag_off_stays_exact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)
    on = _config(1, 4, str(tmp_path / "cache-on"), window_subprocess=False, citations=True)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), on))
    assert plan.chunks
    assert validate_plan(plan) == []
    assert [chunk.metadata["citation"] for chunk in plan.chunks] == [
        "p. 1",  # bare: the headerless lead page
        "pp. 2-3 - Chapter One",
        "pp. 4-6 - Chapter Two",
    ]
    for chunk in plan.chunks:  # structural check for the rest: pages and title agree
        start, end = chunk.metadata["page_start"], chunk.metadata["page_end"]
        pages = f"p. {start}" if start == end else f"pp. {start}-{end}"
        title = chunk.metadata["section"]
        assert chunk.metadata["citation"] == (f"{pages} - {title}" if title else pages)

    off = _config(1, 4, str(tmp_path / "cache-off"), window_subprocess=False)
    plain = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), off))
    assert [dict(chunk.metadata) for chunk in plain.chunks] == [
        {k: v for k, v in chunk.metadata.items() if k != "citation"} for chunk in plan.chunks
    ]
    assert all(
        list(chunk.metadata) == ["strategy", "section", "page_start", "page_end"]
        for chunk in plain.chunks
    )
    assert all("citation" not in chunk.metadata for chunk in plain.chunks)


def test_table_units_ride_structured_output_and_flag_off_stays_exact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = {
        1: [_RichNode("section_header", "Chapter One", 1), _RichNode("text", "intro body", 1)],
        2: [_RichNode("table", "", 2, "| a |")],
        3: [_RichNode("text", "mid body", 3)],
        4: [_RichNode("section_header", "Chapter Two", 4), _RichNode("table", "", 4, "| b |")],
        5: [_RichNode("text", "tail body", 5)],
        6: [_RichNode("text", "end body", 6)],
    }
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    monkeypatch.setattr(_PAGES_TARGET, lambda: _RichConverter(pages))
    on = _config(1, 4, str(tmp_path / "cache-on"), window_subprocess=False, structured_output=True)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), on))
    assert plan.chunks and validate_plan(plan) == []
    table_pages = {2, 4}
    for chunk in plan.chunks:
        covers = any(
            chunk.metadata["page_start"] <= page <= chunk.metadata["page_end"]
            for page in table_pages
        )
        assert (chunk.metadata.get("units") == ["table"]) is covers

    def _boom() -> object:
        raise AssertionError("must use the rich cache")

    monkeypatch.setattr(_PAGES_TARGET, _boom)
    again = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), on))
    assert [chunk.text for chunk in again.chunks] == [chunk.text for chunk in plan.chunks]
    for fresh, cached in zip(plan.chunks, again.chunks, strict=True):
        assert (fresh.metadata["page_start"], fresh.metadata["page_end"]) == (
            cached.metadata["page_start"],
            cached.metadata["page_end"],
        )
        assert fresh.metadata.get("units") == cached.metadata.get("units")

    monkeypatch.setattr(_PAGES_TARGET, lambda: _RichConverter(pages))
    off = _config(1, 4, str(tmp_path / "cache-off"), window_subprocess=False)
    plain = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), off))
    assert plain.chunks and validate_plan(plain) == []
    assert all(
        list(chunk.metadata) == ["strategy", "section", "page_start", "page_end"]
        for chunk in plain.chunks
    )


# ---------------------------------------------------------------------------
# Cache bounds: a record naming foreign pages is a miss (re-parse)
# ---------------------------------------------------------------------------


def test_load_window_cache_rejects_records_outside_the_bounds(tmp_path: Path) -> None:
    key = CacheKey("docling", "a" * 64, 0)
    path = key.path(tmp_path)

    def _seed(record: WindowRecord) -> None:
        save_window_cache(path, key, record)

    _seed(WindowRecord(2, 1, [PageItem(2, "text", "inverted span")]))
    assert load_window_cache(path, key, 1, 2) is None  # start after end
    _seed(WindowRecord(0, 2, [PageItem(1, "text", "early start")]))
    assert load_window_cache(path, key, 1, 2) is None  # start before the window
    _seed(WindowRecord(1, 3, [PageItem(1, "text", "late end")]))
    assert load_window_cache(path, key, 1, 2) is None  # end past the window
    _seed(WindowRecord(1, 2, [PageItem(1, "text", "subset span")]))
    assert load_window_cache(path, key, 1, 4) is None  # subset span: the match is exact
    _seed(WindowRecord(1, 2, [PageItem(3, "text", "wild page")]))
    assert load_window_cache(path, key, 1, 2) is None  # page outside the record span
    _seed(WindowRecord(1, 2, [PageItem(1, "text", "ok"), PageItem(2, "text", "ok")]))
    assert load_window_cache(path, key, 1, 2) is not None  # the honest record loads


def test_stale_cache_record_serves_no_foreign_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    digest = file_sha256(path)
    cache_dir = tmp_path / "cache"
    key = CacheKey("docling", digest, 0)
    save_window_cache(
        key.path(cache_dir), key, WindowRecord(7, 9, [PageItem(7, "text", "foreign text")])
    )
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)
    config = _config(1, 4, str(cache_dir), window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert loader().calls == [(1, 4), (5, 6)]  # the foreign record re-parsed
    assert not any("foreign text" in chunk.text for chunk in plan.chunks)
    assert plan.textbook_summary == {
        "parser": "docling",
        "cache_hits": 0,
        "cache_misses": 2,
        "pages": 6,
        "warning_count": 0,
    }


# ---------------------------------------------------------------------------
# Window outcomes: parser, cache flag, warnings, and the envelope summary
# ---------------------------------------------------------------------------


def test_parse_windows_returns_outcomes_and_marks_cache_hits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["."] * 6)
    loader = _fake_loader(_six_page_nodes())
    monkeypatch.setattr(_PAGES_TARGET, loader)
    settings = settings_from(_config(1, 4, str(tmp_path / "cache"), window_subprocess=False))
    strategy = TextbookStrategy()
    reader, note = open_pdf(path)
    assert reader is not None and note is None
    digest = file_sha256(path)
    warnings: list[str] = []
    outcomes = strategy._parse_windows(path, reader, digest, 6, settings, warnings)
    assert [(o.parser_used, o.cache_hit) for o in outcomes] == [("docling", False)] * 2
    assert [o.record.start_page for o in outcomes] == [1, 5]
    assert warnings == []
    again = strategy._parse_windows(path, reader, digest, 6, settings, warnings)
    assert [(o.parser_used, o.cache_hit) for o in again] == [("docling", True)] * 2
    assert [o.record for o in again] == [o.record for o in outcomes]


def test_summarize_folds_outcomes_and_breaks_parser_ties_alphabetically() -> None:
    outcomes = [
        WindowOutcome(WindowRecord(1, 2, []), "pypdf", True, ()),
        WindowOutcome(WindowRecord(3, 4, []), "docling", False, ("w1",)),
        WindowOutcome(WindowRecord(5, 6, []), "docling", False, ("w2", "w3")),
    ]
    assert summarize(outcomes) == {
        "parser": "docling",
        "cache_hits": 1,
        "cache_misses": 2,
        "pages": 6,
        "warning_count": 3,
    }
    assert summarize([]) == {
        "parser": "",
        "cache_hits": 0,
        "cache_misses": 0,
        "pages": 0,
        "warning_count": 0,
    }


def test_window_warnings_keep_exact_window_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["alpha body", "beta body", "gamma body"])

    class _AlwaysFails(_FakeConverter):
        def convert(self, source: str, page_range: tuple[int, int] | None = None) -> _Result:
            del source, page_range
            raise RuntimeError("docling exploded")

    pages = {
        1: [_Node("section_header", "Chapter One", 1), _Node("text", "alpha body", 1)],
        2: [_Node("text", "beta body", 2)],
        3: [_Node("text", "gamma body", 3)],
    }
    monkeypatch.setattr(_PAGES_TARGET, lambda: _AlwaysFails(pages))
    config = _config(1, 2, str(tmp_path / "cache"), window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert plan.warnings == [
        "docling failed on pages 1 to 2; used pypdf page text",
        "docling failed on pages 3 to 3; used pypdf page text",
    ]


def test_summary_counts_warnings_and_resolves_parser_ties(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "book.pdf", ["alpha body", "beta body"])

    class _HalfBroken(_FakeConverter):
        def convert(self, source: str, page_range: tuple[int, int] | None = None) -> _Result:
            assert page_range is not None
            if page_range[0] > 1:
                raise RuntimeError("docling exploded")
            return super().convert(source, page_range)

    pages = {1: [_Node("section_header", "Chapter One", 1), _Node("text", "alpha body", 1)]}
    monkeypatch.setattr(_PAGES_TARGET, lambda: _HalfBroken(pages))
    config = _config(1, 1, str(tmp_path / "cache"), window_subprocess=False)
    plan = TextbookStrategy().build_chunks("", "book.pdf", _profile(str(path), config))
    assert plan.textbook_summary == {
        "parser": "docling",  # one window each: the tie breaks alphabetically
        "cache_hits": 0,
        "cache_misses": 2,
        "pages": 2,
        "warning_count": 1,
    }


def test_no_text_recovered_still_carries_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_pdf(tmp_path / "blank.pdf", [" ", " ", " "])
    monkeypatch.setattr(_PAGES_TARGET, lambda: None)
    _patch_docling_present(monkeypatch, present=False)
    config = _config(1, 2, str(tmp_path / "cache"))
    plan = TextbookStrategy().build_chunks("", "blank.pdf", _profile(str(path), config))
    assert plan.empty_reason == "no text recovered from the pdf"
    assert plan.textbook_summary == {
        "parser": "pypdf",
        "cache_hits": 0,
        "cache_misses": 2,
        "pages": 3,
        "warning_count": 0,
    }


# ---------------------------------------------------------------------------
# Envelope: the conditional ``textbook`` key (default shape byte-identical)
# ---------------------------------------------------------------------------


def test_textbook_key_is_a_declared_extra_on_the_ingest_rows() -> None:
    from corpus_kb.contracts.catalogue import CORE_OPERATIONS

    rows = {op.name: op for op in CORE_OPERATIONS}
    for name in ("ingest_text", "ingest_file", "ingest_directory"):
        assert "textbook" in rows[name].http_extra, name
        assert "textbook" in rows[name].socket_extra, name


_INGEST_CONFIG: dict[str, object] = {
    "graph": {"extract_entities": False},
    "ingest": {"chunking": {"enabled": False}},
    "embedding": {
        "provider": "pgml",
        "fallback_provider": "ollama",
        "model": "nomic-embed-text",
        "base_url": "http://localhost:65432",
        "dimensions": 768,
        "batch_size": 32,
    },
    "ingestion": {"strategies": {}, "default": "default"},
}


def _patch_stores(monkeypatch: pytest.MonkeyPatch) -> _FakePool:
    """Swap the Postgres store and the embedder for fakes (offline pipeline)."""
    from corpus_kb.tools import ingest_common

    class _FakeStore:
        def __init__(self, pool: object, tenant_id: str = "") -> None:
            self._pool = pool

        async def unchanged_doc_id(
            self, path: str, file_hash: str, declared_visibility: str | None = None
        ) -> None:
            return None

        async def unchanged_hash_doc_id(
            self, file_hash: str, declared_visibility: str | None = None
        ) -> str | None:
            return None

        async def begin_run(self, document: object, file_hash: str) -> tuple[str, str]:
            return "doc-envelope-test", "run-envelope-test"

        async def store_chunks(self, chunks: list[Chunk]) -> set[str]:
            return {str(chunk.chunk_id) for chunk in chunks}

        async def store_vectors(
            self,
            chunks: list[Chunk],
            embedding_model: str,
            dimensions: int = 768,
            vectors_1024: object = None,
        ) -> int:
            return len(chunks)

        async def update_document(self, document: object, file_hash: str) -> None:
            return None

        async def finish_run(
            self, run_id: str, file_hash: str, stages: dict[str, object], errors: list[str]
        ) -> None:
            return None

        async def fail_run(self, run_id: str, error: str) -> None:
            return None

    async def fake_embed_chunks(
        chunks, config, pool=None, text_override=None, document_text=None, meta=None
    ):
        for chunk in chunks:
            chunk.embedding = [0.1] * 768
        return False, None

    monkeypatch.setattr(ingest_common, "PostgresIngestStore", _FakeStore)
    monkeypatch.setattr(ingest_common, "embed_chunks", fake_embed_chunks)
    return _FakePool(_LockConn(acquired=True))


async def test_run_pipeline_carries_the_textbook_key_only_for_textbook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = _patch_stores(monkeypatch)
    from corpus_kb.tools.ingest_common import run_pipeline

    plain = await run_pipeline("plain body text", "text", "plain-src", _INGEST_CONFIG, pool)
    assert plain["status"] == "success"
    assert "textbook" not in plain  # the default envelope is byte-identical

    path = _write_pdf(tmp_path / "book.pdf", [f"body {n}" for n in range(1, 4)])
    config = {
        **_INGEST_CONFIG,
        "textbook": {
            "min_pages": 1,
            "window_pages": 2,
            "parser": "pypdf",
            "cache_dir": str(tmp_path / "cache"),
        },
    }
    result = await run_pipeline(
        "", "text", str(path), config, pool, is_file=True, strategy_name="textbook"
    )
    assert result["status"] == "success"
    assert result["strategy"] == "textbook"
    assert result["textbook"] == {
        "parser": "pypdf",
        "cache_hits": 0,
        "cache_misses": 2,
        "pages": 3,
        "warning_count": 0,
    }
