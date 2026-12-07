"""The ``corpus-kb models`` CLI legs (W1-d): exits, envelopes, rendering.

Hermetic end-to-end: the shared handlers (``tools.models_tools``) and
``load_config`` are faked at the same seams the MCP and HTTP surfaces
use, so the CliRunner exercises the real adapter code — argument
pass-through, exit codes (0 answered, 1 failed, 3 unknown target), the
human rendering, and the ``--json`` envelope — with no downloads.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from corpus_kb.cli import app

runner = CliRunner()

_CFG = {"embedding": {"model": "qwen3-embedding:4b", "dimensions": 2560}}


class _RecordingHandler:
    """Canned envelope + the call args, for pass-through assertions."""

    def __init__(self, envelope: dict[str, Any]) -> None:
        self.envelope = envelope
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"args": args, **kwargs})
        return dict(self.envelope)


def _patch_handler(monkeypatch: pytest.MonkeyPatch, name: str, fake: _RecordingHandler) -> None:
    def _cfg() -> dict[str, Any]:
        return dict(_CFG)

    monkeypatch.setattr("corpus_kb.config.load_config", _cfg)
    monkeypatch.setattr(f"corpus_kb.tools.models_tools.{name}", fake)


def test_pull_json_passes_config_and_target(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = {
        "status": "success",
        "target": "qwen3-embedding:4b",
        "provider": "ollama",
        "notes": "pulled qwen3-embedding:4b through Ollama.",
    }
    fake = _RecordingHandler(envelope)
    _patch_handler(monkeypatch, "models_pull", fake)
    result = runner.invoke(app, ["models", "pull", "embedding", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == envelope
    call = fake.calls[0]
    assert call["args"][0] is None
    assert call["args"][1] == _CFG
    assert call["target"] == "embedding"


def test_pull_idle_note_exits_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = {
        "status": "idle",
        "target": "",
        "provider": "",
        "notes": "Name a target to pull. Nothing was downloaded.",
    }
    fake = _RecordingHandler(envelope)
    _patch_handler(monkeypatch, "models_pull", fake)
    result = runner.invoke(app, ["models", "pull"])
    assert result.exit_code == 0, result.output
    assert "models: idle" in result.output
    assert "Nothing was downloaded" in result.output


def test_list_renders_the_cost_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = {
        "status": "success",
        "target": "",
        "models": [
            {
                "id": "embedding",
                "target": "qwen3-embedding:4b",
                "installed": True,
                "ram_gb": 3.0,
                "disk_gb": 2.6,
            },
            {
                "id": "reranker",
                "target": "qwen3-reranker:4b",
                "installed": False,
                "ram_gb": 3.5,
                "disk_gb": 2.5,
                "pullable": False,
            },
            "not-a-row",
        ],
    }
    fake = _RecordingHandler(envelope)
    _patch_handler(monkeypatch, "models_list", fake)
    result = runner.invoke(app, ["models", "list"])
    assert result.exit_code == 0, result.output
    assert "unified-memory" in result.output  # the RAM rationale header
    assert "[x] embedding: qwen3-embedding:4b" in result.output
    assert "ram 3.0 GB, disk 2.6 GB" in result.output
    assert "[ ] reranker: qwen3-reranker:4b" in result.output
    assert "placeholder" in result.output  # the unpullable-today marker


def test_pull_failure_exits_one(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = {
        "status": "offline",
        "target": "qwen3-embedding:4b",
        "provider": "ollama",
        "notes": "Ollama could not pull the model. The download resumes.",
    }
    fake = _RecordingHandler(envelope)
    _patch_handler(monkeypatch, "models_pull", fake)
    result = runner.invoke(app, ["models", "pull", "embedding"])
    assert result.exit_code == 1, result.output
    assert "models: offline (qwen3-embedding:4b)" in result.output


def test_pull_unknown_target_exits_three(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = {
        "status": "unknown_target",
        "target": "nope",
        "provider": "",
        "notes": "No known model or extra matches the target.",
    }
    fake = _RecordingHandler(envelope)
    _patch_handler(monkeypatch, "models_pull", fake)
    result = runner.invoke(app, ["models", "pull", "nope"])
    assert result.exit_code == 3, result.output


def test_list_json_carries_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = {"status": "success", "models": [], "installed_count": 0, "count": 0}
    fake = _RecordingHandler(envelope)
    _patch_handler(monkeypatch, "models_list", fake)
    result = runner.invoke(app, ["models", "list", "--limit", "7", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == envelope
    assert fake.calls[0]["limit"] == 7


def test_use_refused_prints_the_fix_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope = {
        "status": "refused",
        "model": "qwen3-embedding:4b",
        "refused_reason": "qwen3-embedding:4b is 2560d but the store holds 1024d.",
        "fix": "Run: corpus-kb migrate-width --dimensions 2560 --backend duckdb",
        "notes": "",
    }
    fake = _RecordingHandler(envelope)
    _patch_handler(monkeypatch, "models_use", fake)
    result = runner.invoke(app, ["models", "use", "embedding"])
    assert result.exit_code == 0, result.output
    assert "models: refused (qwen3-embedding:4b)" in result.output
    assert "store holds 1024d" in result.output
    assert "fix: Run: corpus-kb migrate-width" in result.output


def test_use_success_exits_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = {
        "status": "success",
        "model": "qwen3:4b",
        "refused_reason": "",
        "fix": "",
        "notes": "Set judge.model = qwen3:4b. Restart the server to load it.",
    }
    fake = _RecordingHandler(envelope)
    _patch_handler(monkeypatch, "models_use", fake)
    result = runner.invoke(app, ["models", "use", "llm"])
    assert result.exit_code == 0, result.output
    assert "models: success (qwen3:4b)" in result.output
    assert "Restart the server" in result.output
