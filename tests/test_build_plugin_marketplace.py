"""The marketplace build: plugin AND engine in one package, no tests.

Builds the bundled marketplace tree with
``scripts/build_plugin_marketplace.py`` into a temp folder and pins
its contract: the engine files are inside, the tests stay out, carry over, the
marketplace entry matches the manifest, and ``apply_to_marketplace``
touches only the corpus-rag plugin in a checkout.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
for entry in (str(SCRIPTS),):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import build_plugin_marketplace as bpm  # noqa: E402


def test_build_bundles_the_engine(tmp_path: Path) -> None:
    built = bpm.build(tmp_path / "dist")
    plugin = built / "plugins" / "corpus-rag"
    assert plugin.is_dir()
    for name in ("src", "pyproject.toml", "uv.lock"):
        assert (plugin / name).exists(), name
    assert (plugin / "src" / "corpus_kb" / "__init__.py").is_file()
    assert not list(plugin.rglob("__pycache__"))


def test_plugin_only_build_has_no_engine(tmp_path: Path) -> None:
    built = bpm.build(tmp_path / "dist", bundle_engine=False)
    plugin = built / "plugins" / "corpus-rag"
    for name in ("src", "pyproject.toml", "uv.lock"):
        assert not (plugin / name).exists(), name


def test_lean_build_cannot_replace_a_bundled_install(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    (checkout / ".claude-plugin").mkdir(parents=True)
    (checkout / ".claude-plugin" / "marketplace.json").write_text(
        '{"plugins": []}', encoding="utf-8"
    )
    (checkout / "plugins" / "corpus-rag" / "src").mkdir(parents=True)
    lean = bpm.build(tmp_path / "lean", bundle_engine=False)
    with pytest.raises(ValueError, match="bundled"):
        bpm.apply_to_marketplace(lean, checkout)
    assert (checkout / "plugins" / "corpus-rag" / "src").is_dir()


def test_build_ships_no_tests(tmp_path: Path) -> None:
    built = bpm.build(tmp_path / "dist")
    plugin = built / "plugins" / "corpus-rag"
    assert (plugin / "cli_spec.py").is_file()
    assert not (plugin / "tests").exists()
    assert not (plugin / "pytest.ini").exists()
    stray = [p for p in plugin.rglob("*") if p.name.startswith("test_") or p.name == "conftest.py"]
    assert stray == []


def test_build_marketplace_entry_matches_manifest(tmp_path: Path) -> None:
    built = bpm.build(tmp_path / "dist")
    manifest = json.loads(
        (built / "plugins" / "corpus-rag" / ".claude-plugin" / "plugin.json").read_text(
            encoding="utf-8"
        )
    )
    market = json.loads((built / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert len(market["plugins"]) == 1
    entry = market["plugins"][0]
    assert entry["name"] == "corpus-rag"
    assert entry["version"] == manifest["version"]
    assert entry["description"] == manifest["description"]


def test_apply_to_marketplace_keeps_other_plugins(tmp_path: Path) -> None:
    built = bpm.build(tmp_path / "dist")
    checkout = tmp_path / "checkout"
    (checkout / ".claude-plugin").mkdir(parents=True)
    (checkout / "plugins" / "other-plugin").mkdir(parents=True)
    (checkout / "plugins" / "other-plugin" / "keep.txt").write_text("keep", encoding="utf-8")
    other = {"name": "other-plugin", "source": "./plugins/other-plugin", "version": "1.0.0"}
    stale = {"name": "corpus-rag", "source": "./plugins/corpus-rag", "version": "0.11.1"}
    market_path = checkout / ".claude-plugin" / "marketplace.json"
    market_path.write_text(json.dumps({"plugins": [other, stale]}), encoding="utf-8")
    bpm.apply_to_marketplace(built, checkout)
    # The other plugin's folder and entry stay untouched.
    kept = (checkout / "plugins" / "other-plugin" / "keep.txt").read_text(encoding="utf-8")
    assert kept == "keep"
    market = json.loads(market_path.read_text(encoding="utf-8"))
    names = [p["name"] for p in market["plugins"]]
    assert names == ["other-plugin", "corpus-rag"]
    assert market["plugins"][0] == other
    entry = next(p for p in market["plugins"] if p["name"] == "corpus-rag")
    manifest = json.loads(
        (checkout / "plugins" / "corpus-rag" / ".claude-plugin" / "plugin.json").read_text(
            encoding="utf-8"
        )
    )
    assert entry["version"] == manifest["version"]


def test_apply_to_marketplace_refuses_a_non_checkout(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        bpm.apply_to_marketplace(tmp_path / "dist", tmp_path / "not-a-checkout")
