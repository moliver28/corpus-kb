"""The ``corpus-kb lexical-similar`` / ``lexical-duplicates`` CLI legs.

Offline by construction: the pool plumbing is faked at the shared seam
(``cli_ingest._load_config`` / ``_open_pool``) and the ONE tool layer is
stubbed, so exit codes and rendering are exercised without a database.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from corpus_kb.cli import app
from tests.cli_fakes import FakePool

runner = CliRunner()

_CFG: dict[str, Any] = {"embedding": {"model": "nomic-embed-text", "dimensions": 768}}

_CHUNK = "00000000-0000-0000-0000-000000000001"

_ROWS = {
    "status": "success",
    "result": [
        {"chunk_id": "00000000-0000-0000-0000-000000000002", "score": 0.75, "source": "a.txt"},
        {"chunk_id": "00000000-0000-0000-0000-000000000003", "score": 0.5, "source": "b.txt"},
    ],
}

_UNAVAILABLE = {
    "status": "unavailable",
    "reason": "the seed chunk was not found in the corpus",
    "remedy": "Ingest the document that holds this chunk, then run it again.",
    "result": [],
}


class _RecordingTool:
    def __init__(self, envelope: dict[str, object]) -> None:
        self.envelope = envelope
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> dict[str, object]:
        self.calls.append({"args": args, **kwargs})
        return self.envelope


def _patch(monkeypatch: pytest.MonkeyPatch, fake: _RecordingTool) -> FakePool:
    pool = FakePool()

    async def _open(_cfg: dict[str, object]) -> FakePool:
        return pool

    def _cfg() -> dict[str, object]:
        return dict(_CFG)

    monkeypatch.setattr("corpus_kb.cli.cli_lexical_reads._load_config", _cfg)
    monkeypatch.setattr("corpus_kb.cli.cli_lexical_reads._open_pool", _open)
    monkeypatch.setattr("corpus_kb.tools.lexical_similar_tools.lexical_similar", fake)
    return pool


def test_lexical_similar_json_is_the_tool_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _RecordingTool(_ROWS)
    pool = _patch(monkeypatch, fake)

    result = runner.invoke(app, ["lexical-similar", _CHUNK, "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == _ROWS
    assert fake.calls[0]["k"] == 10
    # The lexical ops read nothing from config; the CLI opens the pool
    # with it and passes the tool no config (the dead param is gone).
    assert "config" not in fake.calls[0]
    assert pool.closed is True


def test_lexical_similar_human_rows_and_k_pass_through(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _RecordingTool(_ROWS)
    _patch(monkeypatch, fake)

    result = runner.invoke(app, ["lexical-similar", _CHUNK, "--k", "2"])

    assert result.exit_code == 0, result.output
    assert fake.calls[0]["k"] == 2
    assert "[0.75]" in result.output
    assert "a.txt" in result.output


def test_lexical_similar_unavailable_exits_three_and_names_the_remedy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _RecordingTool(_UNAVAILABLE)
    _patch(monkeypatch, fake)

    result = runner.invoke(app, ["lexical-similar", _CHUNK])

    assert result.exit_code == 3, result.output
    assert "unavailable" in result.output
    assert "the seed chunk was not found" in result.output
    assert "Ingest the document that holds this chunk" in result.output


def test_lexical_duplicates_still_exits_zero_on_an_empty_corpus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _RecordingTool({"status": "success", "result": []})

    async def _dup(*args: Any, **kwargs: Any) -> dict[str, object]:
        return await fake(*args, **kwargs)

    pool = FakePool()

    async def _open(_cfg: dict[str, object]) -> FakePool:
        return pool

    def _cfg() -> dict[str, object]:
        return dict(_CFG)

    monkeypatch.setattr("corpus_kb.cli.cli_lexical_reads._load_config", _cfg)
    monkeypatch.setattr("corpus_kb.cli.cli_lexical_reads._open_pool", _open)
    monkeypatch.setattr("corpus_kb.tools.lexical_similar_tools.lexical_duplicates", _dup)

    result = runner.invoke(app, ["lexical-duplicates", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"status": "success", "result": []}
    assert pool.closed is True


def test_lexical_helps_document_exit_codes() -> None:
    import re

    ansi = re.compile(r"\x1b\[[0-9;]*m")

    def flat_help(command: str) -> str:
        result = runner.invoke(app, [command, "--help"])
        assert result.exit_code == 0
        return " ".join(ansi.sub("", result.output).split())

    similar = flat_help("lexical-similar")
    assert "0 answered" in similar
    assert "1 failed" in similar
    assert "3 not available (the seed chunk is not in the corpus)" in similar
    duplicates = flat_help("lexical-duplicates")
    assert "0 answered" in duplicates
    assert "1 failed" in duplicates
    assert "3 the database is unreachable" in duplicates
    assert "not available" not in duplicates


def test_window_truncated_prints_an_honest_note(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _RecordingTool(
        {
            "status": "success",
            "result": [],
            "reason": None,
            "remedy": None,
            "window_truncated": True,
        }
    )
    _patch(monkeypatch, fake)

    result = runner.invoke(app, ["lexical-similar", _CHUNK])

    assert result.exit_code == 0, result.output
    assert "filled the chunk window" in result.output
    assert "results are partial" in result.output
