"""Packaged-default resource resolution (issue #638, finding 7).

Covers the resolution ladder the ingest pipeline uses for its two
default resources: the ontology and the claim templates. Order under
test: explicit config path, cwd default, packaged copy. Offline by
construction; no database and no Ollama.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from corpus_kb.resource_paths import (
    DEFAULT_ONTOLOGY_PATH,
    DEFAULT_TEMPLATES_DIR,
    cwd_default,
    packaged_resource,
)
from corpus_kb.statements import load_templates
from corpus_kb.tools.ingest_common import ontology
from corpus_kb.tools.pipeline.atomize import _stage_atomize

_MINIMAL_ONTOLOGY = "entity_types:\n  - WIDGET\nrelation_types:\n  - LINKS\n"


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
    config: dict[str, Any] = {"graph": {"ontology_path": "custom/missing-ontology.yaml"}}
    with pytest.raises(ValueError, match="Ontology file not found"):
        ontology(config)


def test_templates_resolve_the_packaged_dir_outside_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wheel-style run (no cwd config/) still gets the shipped templates."""
    monkeypatch.chdir(tmp_path)
    with packaged_resource("config", "claim_templates") as directory:
        catalogue = load_templates(directory)
    assert "statement" in catalogue.ids()


async def test_stage_atomize_uses_packaged_templates_outside_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The atomize stage finds the packaged templates with no cwd config/.

    Zero chunks keep the store out of the picture, so the test stays
    offline while covering the packaged branch of the stage.
    """

    class _Sink:
        gateway = None

    monkeypatch.chdir(tmp_path)
    errors: list[str] = []
    summary = await _stage_atomize(_Sink(), [], [], {"statements": {"enabled": True}}, "t", errors)
    assert summary["status"] == "success"
    assert summary["stored"] == 0
    assert errors == []
