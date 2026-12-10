"""Packaged-default resource resolution (issues #677 and #534 D1).

Covers the resolution ladder the pipelines use for their default
resources: the ontology, the claim templates, and the sentiment
lexicon. Order under test: explicit config value, cwd default, packaged
copy. The first tests are the regression pins for the docker image: a
run whose working directory is not a checkout (no ``config/`` in
sight) must still find the shipped copies. Offline by construction; no
database and no Ollama.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from corpus_kb.resource_paths import (
    DEFAULT_ONTOLOGY_PATH,
    DEFAULT_SENTIMENT_LEXICON_PATH,
    DEFAULT_TEMPLATES_DIR,
    cwd_default,
    packaged_path,
    resolve_ontology_path,
    resolve_sentiment_lexicon_path,
    resolve_templates_dir,
)
from corpus_kb.statements import load_templates
from corpus_kb.tools.ingest_common import ontology
from corpus_kb.tools.pipeline.atomize import _stage_atomize

_MINIMAL_ONTOLOGY = "entity_types:\n  - WIDGET\nrelation_types:\n  - LINKS\n"


class _Sink:
    """A sink whose gateway stays untouched (zero-atom flows never store)."""

    gateway = None


def test_cwd_default_is_none_outside_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No cwd default outside a checkout; the packaged copy must step in."""
    monkeypatch.chdir(tmp_path)
    assert cwd_default(DEFAULT_ONTOLOGY_PATH) is None
    assert cwd_default(DEFAULT_TEMPLATES_DIR) is None


def test_ontology_resolves_the_packaged_copy_outside_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wheel-style run (no cwd config/) still gets the shipped ontology."""
    monkeypatch.chdir(tmp_path)
    ont = ontology({"graph": {}})
    assert ont.entity_types, "the packaged ontology must carry entity types"


def test_ontology_prefers_the_cwd_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cwd ``config/ontology.yaml`` is the operator override."""
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "ontology.yaml").write_text(_MINIMAL_ONTOLOGY, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    ont = ontology({})
    assert "WIDGET" in ont.entity_types


def test_ontology_explicit_path_stays_loud_on_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit non-default path must fail loudly, never fall back."""
    monkeypatch.chdir(tmp_path)
    assert resolve_ontology_path("custom/missing-ontology.yaml") == Path(
        "custom/missing-ontology.yaml"
    )
    config: dict[str, Any] = {"graph": {"ontology_path": "custom/missing-ontology.yaml"}}
    with pytest.raises(ValueError, match="Ontology file not found"):
        ontology(config)


def test_ladder_defaults_match_the_config_defaults() -> None:
    """The ladder's default strings must equal the config default leaves.

    These two strings are the ladder's comparison anchors: a config
    default that drifts from them would turn every shipped-default run
    into a loud missing-path error.
    """
    from corpus_kb.config_defaults import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["graph"]["ontology_path"] == DEFAULT_ONTOLOGY_PATH
    assert DEFAULT_CONFIG["statements"]["templates_dir"] == DEFAULT_TEMPLATES_DIR


def test_templates_resolve_the_packaged_dir_outside_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wheel-style run (no cwd config/) still gets the shipped templates."""
    monkeypatch.chdir(tmp_path)
    assert resolve_templates_dir(None) == packaged_path("config", "claim_templates")
    catalogue = load_templates(resolve_templates_dir(None))
    assert "statement" in catalogue.ids()


async def test_stage_atomize_uses_packaged_templates_outside_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The atomize stage finds the packaged templates with no cwd config/.

    Zero chunks keep the store out of the picture, so the test stays
    offline while covering the packaged branch of the stage.
    """
    monkeypatch.chdir(tmp_path)
    errors: list[str] = []
    summary = await _stage_atomize(_Sink(), [], [], {"statements": {"enabled": True}}, "t", errors)
    assert summary["status"] == "success"
    assert summary["stored"] == 0
    assert errors == []


async def test_stage_atomize_explicit_templates_dir_stays_loud_on_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit non-default templates dir must fail loudly, never fall back."""
    monkeypatch.chdir(tmp_path)
    errors: list[str] = []
    summary = await _stage_atomize(
        _Sink(),
        [],
        [],
        {"statements": {"enabled": True, "templates_dir": "custom/missing-templates"}},
        "t",
        errors,
    )
    assert summary["status"] == "failed"
    assert summary["stored"] == 0
    assert len(errors) == 1
    assert errors[0].startswith("AtomizeError: ")
    assert "claim template directory not found" in errors[0]


# ---------------------------------------------------------------------------
# The sentiment lexicon ladder (issue #534 D1)
# ---------------------------------------------------------------------------


def test_lexicon_resolves_the_packaged_copy_outside_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wheel-style run (no cwd config/) still gets the shipped lexicon."""
    monkeypatch.chdir(tmp_path)
    resolved = resolve_sentiment_lexicon_path(DEFAULT_SENTIMENT_LEXICON_PATH)
    assert resolved == packaged_path("config", "sentiment_lexicon.yaml")
    assert resolved.is_file()


def test_lexicon_prefers_the_cwd_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cwd ``config/sentiment_lexicon.yaml`` is the operator override."""
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "sentiment_lexicon.yaml").write_text(
        "positive: [good]\nnegative: [bad]\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    assert resolve_sentiment_lexicon_path(DEFAULT_SENTIMENT_LEXICON_PATH) == Path(
        "config/sentiment_lexicon.yaml"
    )


def test_lexicon_explicit_path_stays_loud_and_none_stays_none() -> None:
    """An explicit non-default path passes through; None stays None."""
    assert resolve_sentiment_lexicon_path("custom/lexicon.yaml") == Path("custom/lexicon.yaml")
    assert resolve_sentiment_lexicon_path(None) is None


def test_lexicon_default_matches_the_config_default() -> None:
    """The ladder's comparison anchor must equal the config default leaf.

    A config default that drifts from this string would turn every
    shipped-default run into a loud missing-path error.
    """
    from corpus_kb.config import get_default_config

    analysis = get_default_config()["analysis"]
    assert analysis["sentiment"]["lexicon_path"] == DEFAULT_SENTIMENT_LEXICON_PATH
