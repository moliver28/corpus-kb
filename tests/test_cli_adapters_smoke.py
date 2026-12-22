"""CLI adapter smoke legs for catalogue commands with no Typer test.

One operation, one handler, many surfaces: the handlers behind these
commands carry their own op-level tests (statements, beliefs, conflicts,
topics, classification, the method commands); the parity legs cover the
HTTP/socket/MCP surfaces. The CLI adapter itself was never driven. These
tests drive the real Typer commands through ``CliRunner`` with the pool
seam faked, pinning the dispatch, the ``--json`` envelope, and the exit
code mapping.

``extraction-tune`` runs its REAL handler with the ``[tune]`` extra
absent: the typed DependencyMissingError must map to the honest exit
code, not a traceback.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from corpus_kb.cli import app

runner = CliRunner()


@pytest.fixture
def offline_cli(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Patch the two pool seams so a command flow runs without a store."""
    import corpus_kb.cli._plumbing as plumbing
    import corpus_kb.cli.cli_classification as cli_classification
    import corpus_kb.cli.cli_ingest as cli_ingest
    import corpus_kb.cli.cli_ingest_runs as cli_ingest_runs
    import corpus_kb.cli.cli_topics as cli_topics

    cfg: dict[str, Any] = {
        "database": {"backend": "duckdb", "connection_string": "unused.duckdb"},
        "telemetry": {"enabled": False},
    }

    async def no_route(_cfg: object, _op: str, _kwargs: dict[str, object]) -> None:
        return None

    class _FakePool:
        """The pool seam double: flow closes it on every path."""

        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    instance = _FakePool()

    async def fake_pool(_cfg: object) -> object:
        return instance

    monkeypatch.setattr(plumbing, "_routed_result", no_route)
    # The topic/classification/ingest-run modules bind these names at import
    # (``from ...cli_ingest import _load_config``), so patching only the
    # origin leaves them talking to the real database. Patch every holder.
    for module in (cli_ingest, cli_topics, cli_classification, cli_ingest_runs):
        monkeypatch.setattr(module, "_load_config", lambda: cfg)
        monkeypatch.setattr(module, "_open_pool", fake_pool)
    return {"config": cfg, "pool": instance}


def _patch_op(
    monkeypatch: pytest.MonkeyPatch, module: str, op: str, envelope: dict[str, Any]
) -> list[dict[str, Any]]:
    """Replace the tool handler with a canned envelope; return the calls."""
    import importlib

    calls: list[dict[str, Any]] = []

    async def fake(_pool: object, _cfg: object, **kwargs: object) -> dict[str, Any]:
        calls.append(dict(kwargs))
        return dict(envelope)

    target = importlib.import_module(f"corpus_kb.tools.{module}")
    monkeypatch.setattr(target, op, fake)
    return calls


def test_statements_list_cli_dispatches(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    envelope = {
        "status": "success",
        "statements": [{"template_id": "statement", "text": "the atom"}],
    }
    _patch_op(monkeypatch, "statements_tools", "statements_list", envelope)
    result = runner.invoke(app, ["statements-list", "--json", "--limit", "7"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "success"
    assert payload["statements"][0]["template_id"] == "statement"


def test_conflicts_scan_cli_dispatches(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_op(monkeypatch, "conflicts_tools", "conflicts_scan", {"status": "success", "pairs": []})
    result = runner.invoke(app, ["conflicts-scan", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "success"


def test_beliefs_current_cli_dispatches(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_op(
        monkeypatch,
        "beliefs_tools",
        "beliefs_current",
        {"status": "success", "beliefs": []},
    )
    result = runner.invoke(app, ["beliefs-current", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "success"


def test_beliefs_predict_cli_dispatches(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_op(
        monkeypatch,
        "beliefs_tools",
        "beliefs_predict",
        {"status": "success", "prediction": {"verdict": "stable"}},
    )
    result = runner.invoke(
        app,
        [
            "beliefs-predict",
            "--json",
            "--subject",
            "trust",
            "--relation",
            "statement",
            "--object",
            "the vendor",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["prediction"]["verdict"] == "stable"


def test_topics_list_cli_dispatches(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_op(
        monkeypatch,
        "topics_tools",
        "topics_list",
        {"status": "disabled", "note": "topics.enabled is false"},
    )
    result = runner.invoke(app, ["topics-list", "--json"])
    assert result.exit_code == 0, result.output  # disabled is an honest no-op exit
    assert json.loads(result.output)["status"] == "disabled"


def test_classification_list_cli_dispatches(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_op(
        monkeypatch,
        "classification_tools",
        "classification_list",
        {"status": "success", "runs": []},
    )
    result = runner.invoke(app, ["classification-list", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "success"


def test_ingest_run_status_cli_dispatches(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import corpus_kb.tools.ingest_runs as ingest_runs

    async def fake(
        _run_id: object, _pool: object, _config: object, _tenant: object
    ) -> dict[str, Any]:
        return {"status": "success", "run_id": "r1", "state": "completed"}

    monkeypatch.setattr(ingest_runs, "ingest_run_status", fake)
    result = runner.invoke(app, ["ingest-run-status", "--json", "r1"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["state"] == "completed"


def test_method_command_sentiment_screen_dispatches(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_op(
        monkeypatch,
        "sentiment_tools",
        "sentiment_screen",
        {"status": "disabled", "note": "analysis.sentiment.enabled is false"},
    )
    result = runner.invoke(app, ["sentiment-screen", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "disabled"


def test_extraction_tune_without_the_extra_fails_honestly(
    offline_cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The [tune] extra is absent: the typed refusal maps to its exit code.

    The confirmed-statement mining is faked (it only touches the pool);
    the LoRA arm then hits the real lazy torch/peft import and must fail
    with the DependencyMissingError message, never a traceback.
    """
    import corpus_kb.extraction.tune_data as tune_data

    async def fake_mine(
        _pool: object, _tenant: str, *, limit: int = 24, min_confidence: float = 0.8
    ) -> list[dict[str, object]]:
        row = {
            "statement_id": "s1",
            "text": "Elena works at the harbor trust.",
            "confidence": 0.95,
            "entities": [{"name": "Elena", "entity_type": "person"}],
        }
        return [dict(row) for _ in range(8)]

    monkeypatch.setattr(tune_data, "mine_confirmed_statements", fake_mine)
    result = runner.invoke(app, ["extraction-tune", "--json", "--method", "lora"])
    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert "tune extra" in result.output
