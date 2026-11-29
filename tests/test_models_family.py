"""The ``corpus-kb models`` family tests (perf program W1-d).

Offline-forced: every pull path runs against fakes (no network, no
Ollama, no hub), so the honest offline notes are the ASSERTED outcome.
The dimension guard, the write-back flip, and the once-per-process lazy
hook are pinned here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from corpus_kb.models import lazy as models_lazy
from corpus_kb.models import ops as models_ops
from corpus_kb.models.registry import REGISTRY, spec_for
from corpus_kb.tools import models_tools

# ---------------------------------------------------------------------------
# models_pull
# ---------------------------------------------------------------------------


async def test_pull_without_target_is_the_idle_outcome() -> None:
    result = await models_tools.models_pull(None, {}, target="")
    assert result["status"] == "idle"
    assert "Nothing was downloaded" in str(result["notes"])


async def test_pull_unknown_target_names_the_list_command(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await models_tools.models_pull(None, {}, target="does-not-exist")
    assert result["status"] == "unknown_target"
    assert "models list" in str(result["notes"])


async def test_pull_offline_degrades_honestly(monkeypatch: pytest.MonkeyPatch) -> None:
    async def offline(target: str) -> tuple[str, str, str]:
        return (
            "offline",
            "ollama",
            "Ollama could not pull qwen3-embedding:4b. The download resumes"
            " from its cache; re-run the same command.",
        )

    monkeypatch.setattr(models_ops, "pull_model", offline)
    result = await models_tools.models_pull(None, {}, target="embedding")
    assert result["status"] == "offline"
    assert "resumes" in str(result["notes"])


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


# ---------------------------------------------------------------------------
# The lazy first-use hook
# ---------------------------------------------------------------------------


async def test_lazy_hook_pulls_once_then_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def offline(target: str) -> tuple[str, str, str]:
        calls.append(target)
        return "offline", "hf", "the weights download failed: offline"

    monkeypatch.setattr(models_ops, "pull_model", offline)
    models_lazy.reset_attempts()
    provisioned, note = await models_lazy.ensure_once("gliner")
    assert not provisioned
    assert "failed" in note
    provisioned2, note2 = await models_lazy.ensure_once("gliner")
    assert not provisioned2
    assert calls == ["gliner"]  # ONE attempt per process
    assert "models pull gliner" in note2
    models_lazy.reset_attempts()


async def test_lazy_hook_success(monkeypatch: pytest.MonkeyPatch) -> None:
    async def works(target: str) -> tuple[str, str, str]:
        return "success", "hf", "pulled"

    monkeypatch.setattr(models_ops, "pull_model", works)
    models_lazy.reset_attempts()
    provisioned, note = await models_lazy.ensure_once("relex")
    assert provisioned
    assert note == "pulled"
    models_lazy.reset_attempts()


# ---------------------------------------------------------------------------
# First-use extraction honesty (the ml fallback names the models command)
# ---------------------------------------------------------------------------


async def test_ml_fallback_notes_the_models_command() -> None:
    """Without the [ml] extra, the ml backend degrades and names the pull."""
    from corpus_kb.ontology import Ontology
    from corpus_kb.tools.ingest_extract import extract_with_fallback
    from corpus_kb.utils.models import Chunk

    ontology = Ontology.model_validate(
        {
            "entity_types": ["Person"],
            "relation_types": ["Person wrote Person"],
        }
    )
    chunks = [
        Chunk(
            chunk_id="c1",
            document_id="d1",
            chunk_index=0,
            text="Ada wrote code.",
            source_type="text",
        )
    ]
    config: dict[str, object] = {"extraction": {"backend": "ml"}}
    _entities, _relations, extractor_id, stats = await extract_with_fallback(
        chunks, ontology, "d1", config, pool=None
    )
    assert extractor_id.startswith("regex")
    joined = " | ".join(stats.notes)
    assert "models pull gliner" in joined
