"""The ``corpus-kb models`` list, guard, and write-back tests (perf program W1-d).

Pins ``models_list`` rendering/metadata, ``dimension_guard``, ``models_use``,
honest write-back error handling (ValueError + OSError), and ``write_model_key``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from corpus_kb.models import ops as models_ops
from corpus_kb.models.registry import REGISTRY, spec_for
from corpus_kb.tools import models_tools

# ---------------------------------------------------------------------------
# models_list
# ---------------------------------------------------------------------------


async def test_models_list_renders_costs_and_installed_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def all_present() -> set[str]:
        return {spec.id for spec in REGISTRY}

    monkeypatch.setattr(models_ops, "installed_ids", all_present)
    result = await models_tools.models_list(None, {}, limit=100)
    assert result["status"] == "success"
    assert result["installed_count"] == len(REGISTRY)
    ids = {str(row["id"]) for row in result["models"]}
    assert {"embedding", "gliner", "latechunk"} <= ids


async def test_models_list_reports_missing_models(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none_present() -> set[str]:
        return set()

    monkeypatch.setattr(models_ops, "installed_ids", none_present)
    result = await models_tools.models_list(None, {}, limit=100)
    assert result["installed_count"] == 0


async def test_models_list_marks_the_placeholder_and_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def none_present() -> set[str]:
        return set()

    monkeypatch.setattr(models_ops, "installed_ids", none_present)
    result = await models_tools.models_list(None, {}, limit=100)
    rows = {str(row["id"]): row for row in result["models"]}
    assert rows["reranker"]["pullable"] is False  # the Ollama tag is missing upstream
    assert rows["ml"]["provider"] == "extra"  # the [ml] pip extra row
    assert rows["embedding"]["pullable"] is True


# ---------------------------------------------------------------------------
# The dimension guard + models_use
# ---------------------------------------------------------------------------


def test_dimension_guard_refuses_a_width_mismatch() -> None:
    spec = spec_for("embedding")
    assert spec is not None and spec.native_dims == 2560
    allowed, reason = models_ops.dimension_guard(spec, 1024)
    assert not allowed
    assert "migrate-width" in reason


def test_dimension_guard_allows_the_matching_width() -> None:
    spec = spec_for("embedding")
    assert spec is not None
    allowed, reason = models_ops.dimension_guard(spec, 2560)
    assert allowed
    assert reason == ""


def test_dimension_guard_skips_non_embedding_kinds() -> None:
    spec = spec_for("llm")
    assert spec is not None
    allowed, _ = models_ops.dimension_guard(spec, 1024)
    assert allowed


async def test_models_use_refuses_the_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    from corpus_kb import config as config_module

    monkeypatch.setattr(
        config_module,
        "load_config",
        lambda: {"embedding": {"dimensions": 1024}, "database": {"backend": "duckdb"}},
    )
    result = await models_tools.models_use(None, {}, target="embedding")
    assert result["status"] == "refused"
    assert "migrate-width" in str(result["fix"])


async def test_models_use_flips_embedding_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from corpus_kb import config as config_module
    from corpus_kb._setup import config_writeback

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "embedding:\n  model: old-model\n  dimensions: 2560\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        config_module,
        "load_config",
        lambda: {"embedding": {"dimensions": 2560, "model": "old-model"}},
    )
    monkeypatch.setattr(config_writeback, "config_write_target", lambda: cfg_file)
    result = await models_tools.models_use(None, {}, target="embedding")
    assert result["status"] == "success"
    text = cfg_file.read_text(encoding="utf-8")
    assert "model: qwen3-embedding:4b" in text
    assert "old-model" not in text


async def test_models_use_unknown_target(monkeypatch: pytest.MonkeyPatch) -> None:
    from corpus_kb import config as config_module

    monkeypatch.setattr(config_module, "load_config", lambda: {})
    result = await models_tools.models_use(None, {}, target="nope")
    assert result["status"] == "unknown_target"


async def test_use_model_error_names_the_manual_fix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The hits==0 write-back failure is an honest error, never a crash."""
    from corpus_kb import config as config_module

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("embedding:\n  dimensions: 2560\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "load_config", lambda: {"embedding": {"dimensions": 2560}})
    status, model, note = await models_ops.use_model("embedding", cfg_file)
    assert status == "error"
    assert model == "qwen3-embedding:4b"
    assert "no embedding.model line" in note


async def test_use_model_error_when_the_kind_has_no_slot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Extras and weight rows have no config slot; the flip refuses honestly."""
    from corpus_kb import config as config_module

    monkeypatch.setattr(config_module, "load_config", lambda: {"embedding": {"dimensions": 2560}})
    status, model, note = await models_ops.use_model("ml", tmp_path / "config.yaml")
    assert status == "error"
    assert model == "ml"
    assert "no config slot" in note


async def test_use_model_catches_os_error_with_manual_fix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An OSError during config write-back returns an honest error naming the manual edit."""
    from corpus_kb import config as config_module
    from corpus_kb._setup import config_writeback

    cfg_file = tmp_path / "config.yaml"

    def _boom(_path: Path, _block: str, _key: str, _value: str) -> str:
        raise PermissionError("read-only filesystem")

    monkeypatch.setattr(config_module, "load_config", lambda: {"embedding": {"dimensions": 2560}})
    monkeypatch.setattr(config_writeback, "write_model_key", _boom)
    monkeypatch.setattr(config_writeback, "config_write_target", lambda: cfg_file)

    status, model, note = await models_ops.use_model("embedding", cfg_file)
    assert status == "error"
    assert model == "qwen3-embedding:4b"
    assert "read-only filesystem" in note
    assert "embedding.model" in note
    assert str(cfg_file) in note

    envelope = await models_tools.models_use(None, {}, target="embedding")
    assert envelope["status"] == "error"
    assert "embedding.model" in str(envelope["fix"])


# ---------------------------------------------------------------------------
# write_model_key (the ONE model-flip config writer)
# ---------------------------------------------------------------------------


def test_write_model_key_replaces_the_line(tmp_path: Path) -> None:
    from corpus_kb._setup.config_writeback import write_model_key

    cfg = tmp_path / "config.yaml"
    cfg.write_text("embedding:\n  model: old\n  dimensions: 2560\n", encoding="utf-8")
    notice = write_model_key(cfg, "embedding", "model", "qwen3-embedding:4b")
    assert "embedding.model" in notice
    text = cfg.read_text(encoding="utf-8")
    assert "model: qwen3-embedding:4b" in text
    assert "dimensions: 2560" in text  # untouched sibling


def test_write_model_key_refuses_an_ambiguous_file(tmp_path: Path) -> None:
    from corpus_kb._setup.config_writeback import write_model_key

    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "embedding:\n  model: a\nembedding:\n  model: b\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"2 embedding\.model lines"):
        write_model_key(cfg, "embedding", "model", "x")


def test_write_model_key_refuses_a_missing_key(tmp_path: Path) -> None:
    """The hits==0 branch: no key to replace means a named manual fix."""
    from corpus_kb._setup.config_writeback import write_model_key

    cfg = tmp_path / "config.yaml"
    cfg.write_text("embedding:\n  dimensions: 2560\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"no embedding\.model line"):
        write_model_key(cfg, "embedding", "model", "x")
