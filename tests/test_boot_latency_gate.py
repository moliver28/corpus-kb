"""The degraded boot gate's unit surface (latency pass Wave 0c).

The structure rule's scan semantics, the banned-root matching, the
ceiling load, and the exit paths. The timing half runs the real spawn
driver only through the poe target; here it is mocked, so the tests pay
no boots.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.boot_latency_gate import (
    REPO_ROOT,
    _is_banned,
    load_ceiling,
    main,
    structure_violations,
)


def _write(tmp_path: Path, relative: str, text: str) -> Path:
    target = tmp_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def test_structure_rule_flags_module_level_heavy_imports(tmp_path: Path) -> None:
    """Top-of-module unstructured/spacy imports are violations, with positions."""
    _write(tmp_path, "src/pkg/a.py", "import unstructured\nfrom spacy import load\n")
    _write(tmp_path, "src/pkg/b.py", "from unstructured.partition.auto import partition\n")
    _write(tmp_path, "src/pkg/c.py", "import spacy.tokens\n")
    found = structure_violations(tmp_path)
    assert len(found) == 4, found
    assert all(
        "a.py:1" in row or "a.py:2" in row or "b.py:1" in row or "c.py:1" in row for row in found
    )


def test_structure_rule_passes_the_lazy_pattern(tmp_path: Path) -> None:
    """Imports inside functions (and unrelated modules) are sanctioned."""
    _write(
        tmp_path,
        "src/pkg/fine.py",
        "def partition_document(raw: str) -> object:\n"
        "    from unstructured.partition.auto import partition\n\n"
        "    return partition(raw)\n\n"
        "def load_model():\n"
        "    import spacy\n\n"
        "    return spacy.blank('en')\n",
    )
    _write(tmp_path, "src/pkg/other.py", "import json\nfrom pathlib import Path\n")
    assert structure_violations(tmp_path) == []


def test_banned_roots_match_submodules_only() -> None:
    """The root names and their submodules are banned; lookalikes are not."""
    assert _is_banned("unstructured")
    assert _is_banned("unstructured.partition.html")
    assert _is_banned("spacy")
    assert _is_banned("spacy.tokens")
    assert not _is_banned("unstructured_like")
    assert not _is_banned("spacychecks")
    assert not _is_banned("json")


def test_ceiling_loads_from_the_committed_baselines() -> None:
    """The pinned ceiling exists, is an int, and stays a band-edge pin."""
    ceiling = load_ceiling()
    assert isinstance(ceiling, int)
    assert ceiling >= 1000, "the ceiling ratchets down toward the 1 s target, never up"


def test_main_exit_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Structure wins first; timing honors the ceiling and the advisory flag."""
    import scripts.boot_latency_gate as gate

    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(gate, "measure_boot_p50_ms", lambda: 900.0)
    monkeypatch.setattr(gate, "load_ceiling", lambda: 1000)
    assert main([]) == 0
    assert main(["--timing-advisory"]) == 0

    monkeypatch.setattr(gate, "measure_boot_p50_ms", lambda: 1200.0)
    assert main([]) == 1, "a boot over the pinned band fails in check mode"
    assert main(["--timing-advisory"]) == 0, "advisory reports without failing"

    monkeypatch.setattr(gate, "measure_boot_p50_ms", lambda: None)
    assert main([]) == 0, "an honest timing skip passes; the structure rule ran"

    _write(tmp_path, "src/corpus_kb/bad.py", "import unstructured\n")
    assert main([]) == 1, "a structure violation fails before any timing"
    captured = capsys.readouterr()
    assert "module-level" in captured.err


def test_committed_source_tree_is_clean() -> None:
    """The real tree holds no module-level heavy imports (the live scan)."""
    assert structure_violations(REPO_ROOT / "src" / "corpus_kb") == []
