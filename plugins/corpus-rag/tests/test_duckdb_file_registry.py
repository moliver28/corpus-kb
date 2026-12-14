"""duckdb_file follows the registered master URL (backup of a master outside the plugin folder)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import study_registry


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    return tmp_path


def test_registered_master_outside_the_plugin_folder_wins(data: Path) -> None:
    outside = data / "elsewhere" / "master.duckdb"
    registry = study_registry.empty_registry()
    registry["master"] = {
        "database_url": f"duckdb:///{outside}",
        "port": None,
        "backend": "duckdb",
        "pid": None,
    }
    study_registry.registry_path().write_text(json.dumps(registry), encoding="utf-8")
    assert study_registry.duckdb_file() == outside


def test_no_registry_falls_back_to_the_plugin_folder(data: Path) -> None:
    expected = study_registry.data_dir() / "duckdb" / f"{study_registry.database_name()}.duckdb"
    assert study_registry.duckdb_file() == expected
