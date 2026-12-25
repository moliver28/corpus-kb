"""Pipeline policy for shallow textbook chunks: no blurbs, no model work.

A chunk whose metadata carries ``insight_policy: shallow`` stores and
embeds only. The contextual blurb stage and the model extraction stage
both filter it out, and extraction reports the skipped count in its
honesty notes. All-deep runs behave exactly like the pre-policy stages.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from corpus_kb.extraction import ExtractStats
from corpus_kb.tools.ingest_common import build_document
from corpus_kb.tools.pipeline import extract, prepare
from corpus_kb.tools.pipeline.document import IngestDocument
from corpus_kb.tools.pipeline.extract import _stage_extract_entities
from corpus_kb.tools.pipeline.prepare import _prepare_chunks_for_store
from corpus_kb.utils.models import Chunk


def chunk(text: str, metadata: dict[str, object]) -> Chunk:
    """One pipeline chunk with the given plan metadata."""
    return Chunk(document_id="d1", text=text, source_type="text", metadata=metadata)


def doc(chunks: list[Chunk]) -> IngestDocument:
    """The canonical document for one chunk list."""
    return IngestDocument(
        document=build_document("book.pdf", "text", " ".join(c.text for c in chunks)),
        text=" ".join(c.text for c in chunks),
        file_hash="h" * 64,
        source_type="text",
        path="book.pdf",
        chunks=chunks,
    )


class FakeIC:
    """The ingest_common facade double: hashing plus the contextual gate."""

    def __init__(self, *, enabled: bool) -> None:
        self.enabled = enabled

    def _sha256(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _contextual_enabled(self, config: dict[str, Any], source_type: str) -> bool:
        del config, source_type
        return self.enabled


class _GeneratorFromGen:
    """ContextGenerator double: every blurb comes from the shared ``gen``."""

    gen: Any = None

    def __init__(self, config: dict[str, Any]) -> None:
        del config

    def generate_blurbs(self, text: str, texts: list[str]) -> list[str]:
        assert _GeneratorFromGen.gen is not None
        return _GeneratorFromGen.gen(text, texts)


deep = chunk("d", {"insight_policy": "deep"})
shallow = chunk("s", {"insight_policy": "shallow"})
shallow2 = chunk("t", {"insight_policy": "shallow"})


def test_shallow_chunks_get_no_blurb(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only deep chunk texts reach the generator; shallow chunks stay None."""
    seen: list[list[str]] = []

    def gen(doc_text: str, texts: list[str]) -> list[str]:
        del doc_text
        seen.append(texts)
        return ["blurb"] * len(texts)

    _GeneratorFromGen.gen = gen
    monkeypatch.setattr(prepare, "_ic", lambda: FakeIC(enabled=True))
    monkeypatch.setattr("corpus_kb.rag.contextualizer.ContextGenerator", _GeneratorFromGen)
    _prepare_chunks_for_store(doc([deep, shallow]), {}, "d1", [])
    assert seen == [["d"]]
    assert (deep.context_blurb, shallow.context_blurb) == ("blurb", None)


def test_blurbs_off_or_all_deep_match_today(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no shallow chunk the call is the pre-policy call, byte for byte."""
    seen: list[list[str]] = []

    def gen(doc_text: str, texts: list[str]) -> list[str]:
        del doc_text
        seen.append(texts)
        return ["blurb"] * len(texts)

    _GeneratorFromGen.gen = gen
    monkeypatch.setattr(prepare, "_ic", lambda: FakeIC(enabled=True))
    monkeypatch.setattr("corpus_kb.rag.contextualizer.ContextGenerator", _GeneratorFromGen)
    plain = chunk("p", {})
    marked = chunk("q", {"insight_policy": "deep"})
    _prepare_chunks_for_store(doc([plain, marked]), {}, "d1", [])
    assert seen == [["p", "q"]]
    assert (plain.context_blurb, marked.context_blurb) == ("blurb", "blurb")


class ExtractIC:
    """The ingest_common facade double for the extraction stage."""

    def __init__(self, backend_notes: tuple[str, ...] = ("extraction ran",)) -> None:
        self.backend_notes = backend_notes

    def _extract_entities_flag(self, config: dict[str, Any]) -> bool:
        del config
        return True

    def ontology(self, config: dict[str, Any]) -> None:
        del config
        return None

    async def extract_with_fallback(
        self,
        pending: list[Chunk],
        ontology: None,
        document_id: str,
        config: dict[str, Any],
        pool: None = None,
    ) -> tuple[list[Any], list[Any], str, ExtractStats]:
        del ontology, document_id, config, pool
        extractor_saw.extend(c.text for c in pending)
        return [], [], "regex", ExtractStats(backend="regex", notes=self.backend_notes)


class _BareSink:
    """A sink double with no gateway, so the cache path stays off."""

    gateway: None = None


extractor_saw: list[str] = []


async def run_extract(monkeypatch: pytest.MonkeyPatch, chunks: list[Chunk]) -> ExtractStats:
    """Run the extraction stage with the facade patched; return the stats."""
    ic = ExtractIC()
    monkeypatch.setattr(extract, "_ic", lambda: ic)
    del extractor_saw[:]
    _entities, _relations, _extractor_id, stats = await _stage_extract_entities(
        _BareSink(), chunks, "d1", {}, None, []
    )
    return stats


async def test_shallow_chunks_skip_model_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    """The model sees deep chunks only; the note reports the skipped count."""
    stats = await run_extract(monkeypatch, [deep, shallow, shallow2])
    assert "insight_policy: 2 shallow chunks skipped model extraction" in stats.notes
    assert extractor_saw == ["d"]


async def test_all_deep_matches_today(monkeypatch: pytest.MonkeyPatch) -> None:
    """All-deep runs (and unmarked chunks) carry the exact baseline notes."""
    marked = [
        chunk("a", {"insight_policy": "deep"}),
        chunk("b", {"insight_policy": "deep"}),
    ]
    stats = await run_extract(monkeypatch, marked)
    plain = await run_extract(monkeypatch, [chunk("a", {}), chunk("b", {})])
    assert stats.notes == plain.notes == ("extraction ran",)
    assert extractor_saw == ["a", "b"]


async def test_cache_note_counts_deep_chunks_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cache note's denominator is the deep chunk list, not all chunks."""
    cache_box: list[object] = []

    async def fake_lookup(
        ingest_sink: object, chunks: list[Chunk], config: dict[str, Any], pool: object
    ) -> tuple[dict[str, Any], list[Chunk], object, tuple[str, str, str]]:
        del ingest_sink, config, pool
        cache_box.append(object())
        return {}, list(chunks), cache_box[0], ("regex", "mv", "pv")

    async def fake_store(
        cache: object,
        pending: list[Chunk],
        entities: list[Any],
        relations: list[Any],
        key: tuple[str, str, str],
    ) -> None:
        del cache, entities, relations, key

    monkeypatch.setattr(extract, "_cache_lookup", fake_lookup)
    monkeypatch.setattr(extract, "_cache_store", fake_store)
    ic = ExtractIC()
    monkeypatch.setattr(extract, "_ic", lambda: ic)
    _e, _r, _x, stats = await _stage_extract_entities(
        _BareSink(), [deep, shallow], "d1", {}, None, []
    )
    assert "extraction_cache: 0 of 1 chunks served from cache" in stats.notes
    assert "insight_policy: 1 shallow chunks skipped model extraction" in stats.notes
