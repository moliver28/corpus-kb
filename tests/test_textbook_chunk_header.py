"""The ToC path header on planned chunk text (``textbook.plan_enabled``).

With the flag on, every kept planned chunk's stored text reads as one
header line — the block's full toc path joined with `` > `` — then the
original text. The header carries no role word. Flag-off output stays
byte-identical, which the parity test in ``test_textbook_planned``
still proves. The PDF here is generated in-test with pypdf, the same
way ``test_textbook_planned`` builds its books. The pack-level tests
drive ``plan_chunks`` directly with synthetic blocks, no PDF needed.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from corpus_kb.chunking.hierarchy import CHARS_PER_TOKEN, estimate_tokens
from corpus_kb.ingestion.base import TOKEN_BUDGET_CHARS, ChunkPlan, validate_plan
from corpus_kb.ingestion.strategies.textbook_assemble import SectionBlock, plan_chunks
from corpus_kb.ingestion.strategies.textbook_pack import strip_header

_BODY = "body text " * 400


@pytest.fixture
def deep_pdf(tmp_path: Path) -> Path:
    """A three-page book with a two-level outline over one teaching page."""
    pytest.importorskip("pypdf")
    from pypdf import PdfReader, PdfWriter
    from test_textbook_planned import _minimal_pdf

    page = f"Chapter 2. Cells\n2.1 Membranes\n{_BODY}"
    reader = PdfReader(io.BytesIO(_minimal_pdf([page, "index only text", "index only text"])))
    writer = PdfWriter()
    writer.append(reader)
    chapter = writer.add_outline_item(title="Chapter 2. Cells", page_number=0)
    writer.add_outline_item(title="2.1 Membranes", page_number=0, parent=chapter)
    writer.add_outline_item(title="Index", page_number=1)
    path = tmp_path / "deep.pdf"
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def test_flag_on_chunk_text_starts_with_the_path_and_keeps_the_body(deep_pdf: Path) -> None:
    from test_textbook_planned import build

    plan = build(deep_pdf, plan_enabled=True)
    assert validate_plan(plan) == []
    body = [chunk for chunk in plan.chunks if chunk.metadata.get("toc_path") != ["Index"]]
    assert body, "the outlined teaching page must yield planned chunks"
    for chunk in body:
        header, _, rest = chunk.text.partition("\n")
        assert header == "Chapter 2. Cells > 2.1 Membranes"
        assert _BODY in rest


def test_header_joins_the_path_root_first_deepest_last() -> None:
    block = SectionBlock(
        "2.1.1 Transport",
        1,
        1,
        "Transport across membranes.",
        path=("Chapter 2. Cells", "2.1 Membranes", "2.1.1 Transport"),
        role="concept",
        policy="deep",
    )
    _, chunks = plan_chunks([block], "textbook", TOKEN_BUDGET_CHARS, [])
    assert chunks[0].text.partition("\n")[0] == "Chapter 2. Cells > 2.1 Membranes > 2.1.1 Transport"
    assert chunks[0].text.endswith("Transport across membranes.")


def test_header_counts_toward_the_chunk_budget() -> None:
    path = ("Chapter 9. Long Chapter Title With Many Words", "9.9 A Deeply Named Section")
    header = " > ".join(path)
    words = (TOKEN_BUDGET_CHARS // CHARS_PER_TOKEN) * 5 // 4
    block = SectionBlock(path[-1], 1, 1, "word " * words, path=path, role="concept", policy="deep")
    assert estimate_tokens(block.text) > TOKEN_BUDGET_CHARS // CHARS_PER_TOKEN
    _, chunks = plan_chunks([block], "textbook", TOKEN_BUDGET_CHARS, [])
    assert len(chunks) > 1, "the oversized block must hard-split"
    for chunk in chunks:
        assert chunk.text.startswith(f"{header}\n")
        assert len(chunk.text) <= TOKEN_BUDGET_CHARS
    assert validate_plan(ChunkPlan(strategy="textbook", chunks=chunks)) == []


def test_off_plan_blocks_carry_no_header() -> None:
    block = SectionBlock("Free-floating text", 1, 1, "No plan node owns this.")
    _, chunks = plan_chunks([block], "textbook", TOKEN_BUDGET_CHARS, [])
    assert chunks[0].text == "No plan node owns this."
    assert chunks[0].heading_path == ["Free-floating text"]


def test_strip_header_removes_only_its_own_line() -> None:
    path = ["Chapter 2. Cells", "2.1 Membranes"]
    header = " > ".join(path)
    assert strip_header(f"{header}\nbody", path) == "body"
    assert strip_header("body without a header", path) == "body without a header"
    assert strip_header("body without a header", None) == "body without a header"
    assert strip_header("body without a header", []) == "body without a header"
