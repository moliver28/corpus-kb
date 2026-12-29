"""DOCX decompression bombs are refused with a typed error (RED-A-03).

The upload cap bounds compressed bytes only. These tests pin the bounded
ZIP pre-scan, the config-derived decompressed cap, the element cap, and
the chunk fan-out cap. The ZIP guard runs BEFORE the parser builds XML.
"""

from __future__ import annotations

import sys
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from corpus_kb.chunking.unstructured_chunker import chunk_elements
from corpus_kb.content_limits import (
    BYTES_PER_MB,
    MAX_DECOMPRESSED_BYTES,
    MAX_ELEMENT_CHARS,
    OversizedContentError,
    decompressed_cap_for_config,
    enforce_zip_limits,
)
from corpus_kb.errors import PayloadTooLargeError, ValidationError
from corpus_kb.ingestion.base import SourceProfile
from corpus_kb.ingestion.strategies.default import DefaultStrategy
from corpus_kb.partitioning import ElementProxy, partition

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)
_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    "</Relationships>"
)


def _write_bomb(path: Path, body: str) -> None:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{body}</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES)
        archive.writestr("_rels/.rels", _RELS)
        archive.writestr("word/document.xml", document)


def _install_forbidden_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fake unstructured whose partition() fails the test if called."""

    def forbidden(*args: object, **kwargs: object) -> list[object]:
        raise AssertionError("the parser must not run on an oversized archive")

    unstructured = types.ModuleType("unstructured")
    partition_mod = types.ModuleType("unstructured.partition")
    auto_mod = types.ModuleType("unstructured.partition.auto")
    auto_mod.partition = forbidden
    unstructured.partition = partition_mod
    partition_mod.auto = auto_mod
    monkeypatch.setitem(sys.modules, "unstructured", unstructured)
    monkeypatch.setitem(sys.modules, "unstructured.partition", partition_mod)
    monkeypatch.setitem(sys.modules, "unstructured.partition.auto", auto_mod)


def test_config_cap_is_bounded_by_upload_cap() -> None:
    assert decompressed_cap_for_config({"ui": {"spa": {"max_upload_mb": 1}}}) == BYTES_PER_MB
    assert decompressed_cap_for_config({}) == MAX_DECOMPRESSED_BYTES
    assert decompressed_cap_for_config({"ui": {"spa": {"max_upload_mb": 2048}}}) == (
        MAX_DECOMPRESSED_BYTES
    )


def test_zip_guard_refuses_before_parser_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bomb = tmp_path / "bomb.docx"
    _write_bomb(bomb, "A" * 2_000_000)
    _install_forbidden_parser(monkeypatch)

    with pytest.raises(OversizedContentError) as excinfo:
        partition(bomb, max_decompressed_bytes=BYTES_PER_MB)
    assert isinstance(excinfo.value, ValidationError)
    assert isinstance(excinfo.value, PayloadTooLargeError)
    assert (excinfo.value.http_status, excinfo.value.error_type) == (413, "payload_too_large")


def test_default_strategy_uses_config_upload_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bomb = tmp_path / "bomb.docx"
    _write_bomb(bomb, "A" * 2_000_000)
    _install_forbidden_parser(monkeypatch)
    profile = SourceProfile(
        source_type="text",
        is_file=True,
        path=str(bomb),
        config={"ui": {"spa": {"max_upload_mb": 1}}},
    )
    with pytest.raises(OversizedContentError):
        DefaultStrategy().build_chunks("", bomb.name, profile)


def test_zip_guard_refuses_declared_size_over_default_cap(tmp_path: Path) -> None:
    bomb = tmp_path / "declared.docx"
    # Declared uncompressed size alone is over the cap: refused before read.
    _write_bomb(bomb, "A" * (MAX_DECOMPRESSED_BYTES + 1))
    with pytest.raises(OversizedContentError):
        enforce_zip_limits(bomb)


def test_element_size_cap_refuses_giant_element(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = tmp_path / "giant.txt"
    text.write_text("x", encoding="utf-8")

    def fake_partition(source: str, strategy: str = "auto") -> list[object]:
        return [
            SimpleNamespace(
                text="A" * (MAX_ELEMENT_CHARS + 1),
                category="NarrativeText",
                id="e1",
                metadata=None,
            )
        ]

    unstructured = types.ModuleType("unstructured")
    partition_mod = types.ModuleType("unstructured.partition")
    auto_mod = types.ModuleType("unstructured.partition.auto")
    auto_mod.partition = fake_partition
    unstructured.partition = partition_mod
    partition_mod.auto = auto_mod
    monkeypatch.setitem(sys.modules, "unstructured", unstructured)
    monkeypatch.setitem(sys.modules, "unstructured.partition", partition_mod)
    monkeypatch.setitem(sys.modules, "unstructured.partition.auto", auto_mod)

    with pytest.raises(OversizedContentError):
        partition(text)


def test_chunk_fan_out_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    import corpus_kb.chunking.unstructured_chunker as chunker

    monkeypatch.setattr(chunker, "MAX_CHUNKS_PER_DOCUMENT", 2)
    text = "alpha beta " * 5000
    elements = [ElementProxy(text=text, element_type="NarrativeText", element_id="big")]
    with pytest.raises(OversizedContentError):
        chunk_elements(elements, text, document_id="d")
