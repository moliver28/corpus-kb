"""The Law 2 gate unit tests (scripts/capability_gate.py).

The gate counts provision CALL SITES in the AST; these tests pin the
pattern matching (argv forms, call names, the pip API form, INSTALL
sql), the scope (capabilities/ excluded), and the ratchet direction
(above the ceiling fails, at or below passes).
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pytest

from scripts import capability_gate as gate

import _capability_lockstep as lock  # isort: skip  (same instance gate imported)

_BASE_PY = lock.CAPABILITIES_DIR / "base.py"


def test_argv_call_site_counts_once() -> None:
    counts = gate.count_source(
        "import subprocess\ndef f(tag):\n    return subprocess.run(['ollama', 'pull', tag])\n"
    )
    assert counts == {"ollama pull": 1}


def test_returned_argv_literal_counts_once() -> None:
    counts = gate.count_source(
        "import sys\n"
        "def f(extra):\n"
        "    return [sys.executable, '-m', 'pip', 'install', f'x[{extra}]']\n"
    )
    assert counts == {"pip install": 1}


def test_call_name_patterns_count() -> None:
    counts = gate.count_source(
        "from transformers import AutoModel\n"
        "def f(name):\n"
        "    return AutoModel.from_pretrained(name)\n"
    )
    assert counts == {"from_pretrained": 1}


def test_install_sql_counts() -> None:
    counts = gate.count_source("def f(con):\n    return con.execute('INSTALL fts')\n")
    assert counts == {"INSTALL": 1}


def test_load_sql_does_not_count() -> None:
    counts = gate.count_source("def f(con):\n    return con.execute('LOAD fts')\n")
    assert counts == {}


def test_pip_api_form_counts() -> None:
    counts = gate.count_source(
        "def f(argv):\n    import pip._internal\n    return pip._internal.main(argv)\n"
    )
    assert counts == {"pip-api": 1}


def test_harmless_calls_do_not_count() -> None:
    counts = gate.count_source(
        "import subprocess\n"
        "def f():\n"
        "    subprocess.run(['ollama', 'list'])\n"
        "    return ['docker', 'compose', 'version']\n"
    )
    assert counts == {}


def test_an_argv_literal_counts_once_not_twice() -> None:
    counts = gate.count_source("import subprocess\nsubprocess.run(['git', 'clone', url])\n")
    assert counts == {"git clone": 1}


def test_capabilities_directory_is_out_of_scope() -> None:
    paths = {str(path) for path in gate.iter_py_files()}
    assert not any(r"corpus_kb\registry\capabilities" in path for path in paths)
    assert not any(path.endswith("capability_gate.py") for path in paths)
    assert any(path.endswith("engine_install.py") for path in paths)


def test_gate_fails_above_the_ceiling(tmp_path: Path, monkeypatch: Any) -> None:
    baseline = tmp_path / "baselines.json"
    baseline.write_text(json.dumps({"capability_gate": {"call_sites_max": 0}}), encoding="utf-8")
    monkeypatch.setattr(gate, "BASELINE_PATH", baseline)
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(gate, "iter_py_files", lambda: [tmp_path / "one.py"])
    monkeypatch.setattr(gate, "count_file", lambda _path: {"ollama pull": 1})
    assert gate.main([]) == 1


def test_gate_passes_at_the_ceiling(tmp_path: Path, monkeypatch: Any) -> None:
    baseline = tmp_path / "baselines.json"
    baseline.write_text(json.dumps({"capability_gate": {"call_sites_max": 19}}), encoding="utf-8")
    monkeypatch.setattr(gate, "BASELINE_PATH", baseline)
    monkeypatch.setattr(gate, "iter_py_files", lambda: [])
    monkeypatch.setattr(gate, "count_file", lambda _path: {})
    assert gate.main([]) == 0


def test_committed_baseline_pins_the_live_count() -> None:
    """The recorded ceiling EQUALS the true count (exact pin, size-ratchet precedent).

    An equality pin blocks ceiling inflation: a PR that adds a provision
    call site outside the table must move the number down in the same
    PR that removes one, never silently raise the ceiling.
    """
    baseline = json.loads(gate.BASELINE_PATH.read_text(encoding="utf-8"))
    ceiling = int(baseline["capability_gate"]["call_sites_max"])
    total = sum(sum(gate.count_file(path).values()) for path in gate.iter_py_files())
    assert total == ceiling


# ---------------------------------------------------------------------------
# The W4 key lockstep (degraded program W4-6): both directions.
# The lockstep lives in ``scripts/_capability_lockstep.py``; the tests
# patch that module's constants.
# ---------------------------------------------------------------------------


def test_live_rows_pass_the_key_lockstep() -> None:
    """Every shipped Row construction declares both keys with valid values."""
    assert gate.row_key_lockstep_failures() == []


def test_live_bridge_names_are_catalogue_ops() -> None:
    """The pinned bridge ops all exist in the catalogue (no stray name)."""
    assert gate.bridge_lockstep_failures() == []


def test_lockstep_fails_on_an_undeclared_row() -> None:
    """A Row construction missing a W4 key fails (undeclared row)."""
    source = (
        "from corpus_kb.registry.capabilities.base import Row\n"
        "Row(id='x', kind='service', probe=None, provision=None, reuse='r',\n"
        "    trigger='explicit', owner='F1', ollama_class=None)\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "base.py").write_text(_BASE_PY.read_text(encoding="utf-8"), encoding="utf-8")
        (root / "row_mod.py").write_text(source, encoding="utf-8")
        monkey = pytest.MonkeyPatch()
        with monkey.context() as m:
            m.setattr(lock, "CAPABILITIES_DIR", root)
            failures = gate.row_key_lockstep_failures()
        assert any("undeclared row" in line for line in failures)


def test_lockstep_fails_on_a_stray_key() -> None:
    """A Row construction with a key outside the contract fails (stray key)."""
    source = (
        "from corpus_kb.registry.capabilities.base import Row\n"
        "Row(id='x', kind='service', probe=None, provision=None, reuse='r',\n"
        "    trigger='explicit', owner='F1', ollama_class=None,\n"
        "    needs_vectors=None, bogus_key=1)\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "base.py").write_text(_BASE_PY.read_text(encoding="utf-8"), encoding="utf-8")
        (root / "row_mod.py").write_text(source, encoding="utf-8")
        monkey = pytest.MonkeyPatch()
        with monkey.context() as m:
            m.setattr(lock, "CAPABILITIES_DIR", root)
            failures = gate.row_key_lockstep_failures()
        assert any("stray key" in line for line in failures)


def test_lockstep_fails_on_an_invalid_class_value() -> None:
    """A class outside embed/generate/rerank/None fails (invalid value)."""
    source = (
        "from corpus_kb.registry.capabilities.base import Row\n"
        "Row(id='x', kind='service', probe=None, provision=None, reuse='r',\n"
        "    trigger='explicit', owner='F1', ollama_class='summarize',\n"
        "    needs_vectors=None)\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "base.py").write_text(_BASE_PY.read_text(encoding="utf-8"), encoding="utf-8")
        (root / "row_mod.py").write_text(source, encoding="utf-8")
        monkey = pytest.MonkeyPatch()
        with monkey.context() as m:
            m.setattr(lock, "CAPABILITIES_DIR", root)
            failures = gate.row_key_lockstep_failures()
        assert any("invalid ollama_class value" in line for line in failures)


def test_bridge_lockstep_fails_on_a_stray_name() -> None:
    """A bridge op name outside the catalogue fails (stray bridge name)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        target = root / lock.OP_CLASSES_REL
        target.parent.mkdir(parents=True)
        target.write_text(
            '_BRIDGE: dict[str, tuple[str | None, bool]] = {"no_such_op": ("embed", True)}\n',
            encoding="utf-8",
        )
        monkey = pytest.MonkeyPatch()
        with monkey.context() as m:
            m.setattr(lock, "PACKAGE_ROOT", root)
            failures = gate.bridge_lockstep_failures()
        assert any("stray bridge op" in line for line in failures)
