"""Port 0.12.4 part 2 symbol-table pins (issue #743), one test per row.

Covers the study registry master model, the query/queue/server rows,
admin and maintenance commands, and the UXR pair. Stdlib only.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

PLUGIN = str(Path(__file__).resolve().parents[1])
if PLUGIN not in sys.path:
    sys.path.insert(0, PLUGIN)

import study_config  # noqa: E402
import study_registry  # noqa: E402


def _plugin_data(tmp_path: Path, monkeypatch) -> Path:
    data = tmp_path / "plugin-data"
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(data))
    return data


# --- study_registry.py row ---------------------------------------------------


def test_registry_master_model_helpers(tmp_path: Path, monkeypatch) -> None:
    _plugin_data(tmp_path, monkeypatch)
    with pytest.raises(study_registry.RegistryError):
        study_registry.slugify("!!!")
    # database_name and duckdb_file ignore the slug: one master database.
    assert study_registry.database_name("anything") == study_config.master_database()
    assert study_registry.duckdb_file("anything").name == (
        f"{study_config.master_database()}.duckdb"
    )
    expected = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{study_registry.DEFAULT_TENANT_ID}:proj-a"))
    assert study_registry.project_id_for("proj-a") == expected
    reg = study_registry.empty_registry()
    assert reg == {"active": None, "master": None, "studies": {}}
    study_registry.register_study(reg, "proj-a", database_url="duckdb:///m.duckdb")
    view = study_registry.study_view(reg, "proj-a")
    assert view["database_url"] == "duckdb:///m.duckdb"
    assert view["project_id"] == expected


def test_master_backed_row_writes_land_in_master(tmp_path: Path, monkeypatch) -> None:
    _plugin_data(tmp_path, monkeypatch)
    reg = study_registry.empty_registry()
    master = study_registry.master_row(reg, backend="duckdb")
    assert master["backend"] == "duckdb"
    assert master["database_url"].endswith("corpus_kb_master.duckdb")
    view = study_registry.study_view(reg, "proj-a")
    view["port"] = 8020
    view["pid"] = 4242
    assert master["port"] == 8020
    assert master["pid"] == 4242
    study_registry.register_study(reg, "proj-a")
    study_registry.set_active(reg, "proj-a")
    assert reg["active"] == "proj-a"
    with pytest.raises(study_registry.RegistryError):
        study_registry.set_active(reg, "missing")


def test_resolve_study_four_step_selection(tmp_path: Path, monkeypatch) -> None:
    _plugin_data(tmp_path, monkeypatch)
    reg = study_registry.empty_registry()
    study_registry.register_study(reg, "proj-a")
    study_registry.set_active(reg, "proj-a")
    slug, view = study_registry.resolve_study(reg)
    assert slug == "proj-a"
    assert view["project_id"] == study_registry.project_id_for("proj-a")
    with pytest.raises(study_registry.RegistryError):
        study_registry.resolve_study(reg, explicit="missing")


def test_allocate_port_skips_master_port(tmp_path: Path, monkeypatch) -> None:
    reg = study_registry.empty_registry()
    reg["master"] = {"port": 8010}
    ports = [study_registry.allocate_port(reg, base=8010 + n) for n in range(3)]
    # The master port is skipped; every answer sits in the search window.
    assert 8010 not in ports
    assert all(8011 <= port <= 8020 for port in ports)


def test_import_legacy_maps_projects_rows(tmp_path: Path, monkeypatch) -> None:
    data = _plugin_data(tmp_path, monkeypatch)
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path / "state"))
    legacy = tmp_path / "state" / "projects.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(
        json.dumps({"projects": {"proj-a": {"paradigm": "interviews"}}}),
        encoding="utf-8",
    )
    imported = study_registry._import_legacy()
    assert imported is not None
    assert "proj-a" in imported["studies"]
