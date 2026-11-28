"""The directory walk reports skipped files (issue #638, finding 8).

Offline by construction: ``ingest_file`` is a stub at the same seam the
CLI fakes use, so the envelope checks need no database.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from corpus_kb.tools.ingest_tools import ingest_directory


async def _fake_ingest_file(file_path: str, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
    return {"status": "success", "entity_count": 0, "file": file_path}


def test_ingest_directory_reports_skipped_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file outside WATCH_SUFFIXES lands in ``skipped`` with its reason."""
    (tmp_path / "note.md").write_text("hello", encoding="utf-8")
    (tmp_path / "run.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("corpus_kb.tools.ingest_tools.ingest_file", _fake_ingest_file)
    summary = asyncio.run(ingest_directory(str(tmp_path), object(), config={}))
    assert summary["status"] == "success"
    assert summary["files_processed"] == 1
    assert summary["skipped"] == [f"{tmp_path / 'run.json'} (unsupported extension)"]


def test_ingest_directory_keeps_the_skipped_key_when_nothing_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key stays in the envelope (stable shape) with an empty list."""
    (tmp_path / "note.md").write_text("hello", encoding="utf-8")
    monkeypatch.setattr("corpus_kb.tools.ingest_tools.ingest_file", _fake_ingest_file)
    summary = asyncio.run(ingest_directory(str(tmp_path), object(), config={}))
    assert summary["status"] == "success"
    assert summary["skipped"] == []
