"""Niche dependency laziness and extras (issue #784).

The three niche packages (google-auth, python-pptx, defusedxml) moved out
of the base requirements into focused extras. A base install must boot,
list strategies, and resolve plain text without touching any of them.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# Blocked at import: any module-level import raises ModuleNotFoundError.
_BLOCKED = ("google.auth", "pptx", "defusedxml")

_PROBE_SCRIPT = "\n".join(
    [
        "import sys",
        "sys.path.insert(0, sys.argv[1])",
        *[f"sys.modules[{name!r}] = None" for name in _BLOCKED],
        "import corpus_kb.cli  # noqa: F401",
        "import corpus_kb.tools.ingest_url_tools  # noqa: F401",
        "import corpus_kb.web.google_slides  # noqa: F401",
        "import corpus_kb.coding.refi_qda  # noqa: F401",
        "from corpus_kb.ingestion.base import SourceProfile",
        "from corpus_kb.ingestion.registry import (",
        "    get_strategy, resolve_strategy, strategy_names,",
        ")",
        "names = strategy_names()",
        "assert 'default' in names and 'pptx_structure' in names",
        "get_strategy('default')",
        "plan = get_strategy('pptx_structure').build_chunks(",
        "    'raw', 'x.pptx', SourceProfile(source_type='pptx', is_file=False, path='x.pptx')",
        ")",
        "assert plan.empty_reason == 'pptx parsing requires a file source'",
        "resolved = resolve_strategy(",
        "    'text', 'notes.txt', 'Plain prose, no headings.',",
        "    {'ingestion': {'strategies': {}, 'default': 'default'}},",
        ")",
        "assert resolved.strategy.name == 'default'",
        "print('NICHE-DEPS-LAZY-OK')",
    ]
)


def test_base_paths_do_not_import_niche_dependencies(tmp_path: Path) -> None:
    """CLI, registry, strategy resolution, and web modules stay dep-free."""
    script = tmp_path / "_niche_probe.py"
    script.write_text(_PROBE_SCRIPT, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(script), str(REPO / "src")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "NICHE-DEPS-LAZY-OK" in result.stdout


def test_base_dependencies_leave_the_three_niche_packages_out() -> None:
    with (REPO / "pyproject.toml").open("rb") as handle:
        pyproject = tomllib.load(handle)
    base = pyproject["project"]["dependencies"]
    extras = pyproject["project"]["optional-dependencies"]
    assert not any("google-auth" in dep for dep in base)
    assert not any("python-pptx" in dep for dep in base)
    assert not any("defusedxml" in dep for dep in base)
    assert any("google-auth" in dep for dep in extras["slides"])
    assert any("python-pptx" in dep for dep in extras["pptx"])
    assert any("defusedxml" in dep for dep in extras["pptx"])
    assert any("defusedxml" in dep for dep in extras["refi-qda"])


def test_plugin_optional_extras_expose_the_new_extras() -> None:
    import ast

    source = (REPO / "plugins" / "corpus-rag" / "engine_install.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [getattr(target, "id", None) for target in node.targets]
            if "OPTIONAL_EXTRAS" in names:
                extras = ast.literal_eval(node.value)
                assert {"pptx", "slides", "refi-qda"} <= set(extras)
                return
    raise AssertionError("OPTIONAL_EXTRAS assignment not found")


def test_missing_pptx_extra_raises_the_typed_dependency_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from corpus_kb.errors import DependencyMissingError
    from corpus_kb.ingestion.base import SourceProfile
    from corpus_kb.ingestion.registry import get_strategy

    deck = tmp_path / "deck.pptx"
    deck.write_bytes(b"PK\x03\x04")
    monkeypatch.setitem(sys.modules, "pptx", None)
    strategy = get_strategy("pptx_structure")
    with pytest.raises(DependencyMissingError, match=r"corpus-kb\[pptx\]"):
        strategy.build_chunks(
            "", "deck.pptx", SourceProfile(source_type="pptx", is_file=True, path=str(deck))
        )


def test_missing_slides_extra_raises_the_typed_dependency_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from corpus_kb.errors import DependencyMissingError
    from corpus_kb.web.google_slides import _load_signer

    monkeypatch.setitem(sys.modules, "google.auth", None)
    monkeypatch.delitem(sys.modules, "google.auth.crypt", raising=False)
    with pytest.raises(DependencyMissingError, match=r"corpus-kb\[slides\]"):
        _load_signer("/missing/service-account.json")


def test_missing_refi_qda_extra_raises_the_typed_dependency_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from corpus_kb.coding.refi_qda import import_project
    from corpus_kb.errors import DependencyMissingError

    monkeypatch.setitem(sys.modules, "defusedxml", None)
    with pytest.raises(DependencyMissingError, match=r"corpus-kb\[refi-qda\]"):
        import_project("<Project/>")
