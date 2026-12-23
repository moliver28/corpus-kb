"""Tests for the Unstructured partitioning layer and element chunker."""

from __future__ import annotations

import subprocess
import sys
import types
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest

from corpus_kb.chunking.unstructured_chunker import MAX_CHUNK_CHARS, chunk_elements
from corpus_kb.partitioning import ElementProxy, partition

_FIXTURES = Path(__file__).parent / "fixtures"


def test_partition_markdown_auto_round_trip() -> None:
    """Partitioning a markdown fixture yields chunks with exact char offsets."""
    path = _FIXTURES / "ontology_sample.md"
    original_text = path.read_text(encoding="utf-8")

    try:
        elements = partition(path, strategy="auto")
    except ImportError as exc:
        if "partition_md" not in str(exc):
            raise
        pytest.skip("partition_md not available")
    chunks = chunk_elements(elements, original_text, document_id="doc-md")

    assert len(chunks) > 0
    for chunk in chunks:
        assert chunk.source_start_char is not None
        assert chunk.source_end_char is not None
        assert chunk.source_start_char < chunk.source_end_char
        assert len(chunk.text) > 0
        assert original_text[chunk.source_start_char : chunk.source_end_char] == chunk.text
        assert chunk.document_id == "doc-md"
        assert "element_type" in chunk.metadata
        assert "parent_id" in chunk.metadata
        assert "heading_path" in chunk.metadata


def test_partition_text_fast() -> None:
    """Fast partitioning of a plain text fixture returns non-empty chunks."""
    path = _FIXTURES / "sample.txt"
    original_text = path.read_text(encoding="utf-8")

    elements = partition(path, strategy="fast")
    chunks = chunk_elements(elements, original_text, document_id="doc-txt")

    assert len(chunks) >= 1
    for chunk in chunks:
        assert len(chunk.text) > 0


def test_partition_missing_file() -> None:
    """Partitioning a non-existent path raises FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        partition("nonexistent.md")


def test_partition_without_the_parser_names_the_parse_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing parser import fails with the install hint, not a raw error."""
    monkeypatch.setitem(sys.modules, "unstructured.partition.auto", None)
    with pytest.raises(ModuleNotFoundError, match=r"corpus-kb\[parse\]"):
        partition("nonexistent.md")


@pytest.mark.requires_hi_res
def test_partition_pdf_hi_res() -> None:
    """Hi-res partitioning of a small PDF returns non-empty, valid chunks."""
    path = _FIXTURES / "sample.pdf"

    elements = partition(path, strategy="hi_res")
    original_text = "".join(element.text for element in elements)
    chunks = chunk_elements(elements, original_text, document_id="doc-pdf")

    assert len(chunks) >= 1
    for chunk in chunks:
        assert len(chunk.text) > 0
        assert chunk.source_start_char is not None
        assert chunk.source_end_char is not None
        assert chunk.source_start_char < chunk.source_end_char


def test_chunk_elements_splits_oversized_element() -> None:
    """One element over the plan budget splits; slices stay exact and ordered."""
    # No newlines at all: the splitter must fall through to whitespace cuts.
    text = ("alpha beta gamma delta " * 2500).strip()  # ~55k chars, one element
    elements = [ElementProxy(text=text, element_type="NarrativeText", element_id="big")]
    chunks = chunk_elements(elements, text, document_id="d")

    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk.text) <= MAX_CHUNK_CHARS
        assert chunk.metadata["element_type"] == "NarrativeText"
    assert "".join(chunk.text for chunk in chunks) == text
    for prev, nxt in pairwise(chunks):
        assert nxt.source_start_char == prev.source_end_char
        assert nxt.start_line >= prev.end_line


def test_chunk_elements_oversized_prefers_paragraph_cuts() -> None:
    """A giant multi-paragraph element splits at blank lines, not mid-word."""
    para = "Sentence one. Sentence two. Sentence three.\n\n"
    text = para * 300  # ~13.5k chars of clean paragraphs
    elements = [ElementProxy(text=text, element_type="NarrativeText", element_id="big")]
    chunks = chunk_elements(elements, text, document_id="d")

    assert len(chunks) > 1
    assert "".join(chunk.text for chunk in chunks) == text
    for chunk in chunks:
        assert len(chunk.text) <= MAX_CHUNK_CHARS
        assert chunk.text.rstrip().endswith("Sentence three.")


# --- The lazy unstructured seam (perf program W2-r) -------------------------


def test_partitioning_module_defers_unstructured_import() -> None:
    """The module carries no module-level partitioner import."""
    import corpus_kb.partitioning as mod

    assert not hasattr(mod, "_unstructured_partition")


def test_partitioning_boot_never_imports_unstructured(tmp_path: Path) -> None:
    """A fresh process imports the boot stack with no unstructured in sys.modules.

    The same process then runs one real partition call and the module is
    present. This pins the user-facing claim: CLI, MCP, and server start
    pay nothing for the unstructured chain until partitioning runs.
    """
    sample = tmp_path / "seam.txt"
    sample.write_text("hello seam world", encoding="utf-8")
    code = f"""
import sys

import corpus_kb.cli
import corpus_kb.partitioning
import corpus_kb.web.sections

loaded = [m for m in sys.modules if m == "unstructured" or m.startswith("unstructured.")]
assert not loaded, f"unstructured imported at boot: {{loaded[:5]}}"

from corpus_kb.partitioning import partition

proxies = partition(r"{sample}", strategy="fast")
assert proxies, "partition returned no elements"
assert "unstructured.partition.auto" in sys.modules, "first call did not import unstructured"
print("SEAM OK")
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "SEAM OK" in result.stdout


def test_partition_resolves_deferred_import_from_fake_module(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A fake unstructured module proves the import resolves inside the call.

    The fake stands in for the real dependency, so the test needs no live
    unstructured install to pass.
    """
    calls: list[dict[str, str]] = []
    element = SimpleNamespace(text="hello", category="NarrativeText", id="e1", metadata=None)

    def fake_partition(source: str, strategy: str = "auto") -> list[object]:
        calls.append({"source": source, "strategy": strategy})
        return [element]

    unstructured = types.ModuleType("unstructured")
    partition_mod = types.ModuleType("unstructured.partition")
    auto_mod = types.ModuleType("unstructured.partition.auto")
    auto_mod.partition = fake_partition
    unstructured.partition = partition_mod
    partition_mod.auto = auto_mod
    monkeypatch.setitem(sys.modules, "unstructured", unstructured)
    monkeypatch.setitem(sys.modules, "unstructured.partition", partition_mod)
    monkeypatch.setitem(sys.modules, "unstructured.partition.auto", auto_mod)

    path = tmp_path / "doc.txt"
    path.write_text("hello world", encoding="utf-8")
    proxies = partition(path, strategy="fast")

    assert calls == [{"source": str(path), "strategy": "fast"}]
    assert proxies[0].text == "hello"
    assert proxies[0].element_type == "NarrativeText"
