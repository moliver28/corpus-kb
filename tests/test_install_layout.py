"""The layout-aware extra-install command (issue #464 follow-up).

Momus review of PR #517 (P2 + P3): the editable ``pip install -e`` form
is clone-only advice, so every extra-install hint must route through
``corpus_kb.install_layout``. These tests pin the real detector (no
monkeypatched ``_clone_layout`` seam): an installed-layout simulation
for both branches, plus the package-data absence a wheel install
relies on.
"""

from __future__ import annotations

import importlib.resources
from pathlib import Path

import pytest

from corpus_kb import install_layout
from corpus_kb._setup import setup_assets


def test_pyproject_toml_is_not_package_data() -> None:
    """The wheel ships no pyproject.toml, or wheel installs read as clones.

    The detector reads a packaged pyproject.toml as "clone layout"
    (packaged copy wins, the setup_assets rule). Someone adding
    pyproject.toml to the package-data globs would flip every wheel and
    pipx install to clone advice; this test fails first.
    """
    ref = importlib.resources.files("corpus_kb").joinpath("pyproject.toml")
    assert not ref.is_file()


def test_is_clone_layout_true_with_a_checkout_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A checkout root holding pyproject.toml reads as a clone."""
    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: tmp_path)
    assert install_layout.is_clone_layout() is True


def test_is_clone_layout_false_for_an_installed_layout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No packaged copy and no checkout root reads as a wheel/pipx install."""
    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    empty = tmp_path / "site-packages"
    empty.mkdir()
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: empty)
    assert install_layout.is_clone_layout() is False


def test_extra_install_command_clone_form(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A clone layout gets the editable form."""
    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: tmp_path)
    assert install_layout.extra_install_command("inductive") == 'pip install -e ".[inductive]"'


def test_extra_install_command_package_form(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An installed layout gets the package-name form (pipx-safe)."""
    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    empty = tmp_path / "site-packages"
    empty.mkdir()
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: empty)
    assert install_layout.extra_install_command("latechunk") == 'pip install "corpus-kb[latechunk]"'


def test_extra_install_command_matches_this_layout() -> None:
    """The live command agrees with the detector on this environment."""
    command = install_layout.extra_install_command("inductive")
    if install_layout.is_clone_layout():
        assert command == 'pip install -e ".[inductive]"'
    else:
        assert command == 'pip install "corpus-kb[inductive]"'


def test_latechunk_install_hint_routes_through_install_layout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The latechunk error hint carries the layout-aware pip form (issue #526).

    The sixth clone-only site (``rag/embedders/_latechunk_types.py``)
    precomputes its hint at import, so the installed-layout routing is
    pinned by reloading the shim under that layout simulation. String
    assertions only; the module namespace is snapshotted and restored so
    the reload leaks no new class objects to later tests.
    """
    import importlib

    from corpus_kb.rag.embedders import _latechunk_types as shim

    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    empty = tmp_path / "site-packages"
    empty.mkdir()
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: empty)
    saved = dict(shim.__dict__)
    try:
        importlib.reload(shim)
        assert 'pip install "corpus-kb[latechunk]"' in shim._INSTALL_HINT
        assert 'pip install -e ".[latechunk]"' not in shim._INSTALL_HINT
    finally:
        shim.__dict__.clear()
        shim.__dict__.update(saved)


def test_extra_install_args_clone_form(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A clone gets the editable argv pip can run from the checkout root."""
    import sys

    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: tmp_path)
    assert install_layout.extra_install_args("duckdb") == [
        sys.executable,
        "-m",
        "pip",
        "install",
        "-e",
        ".[duckdb]",
    ]


def test_extra_install_args_package_form(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An installed layout gets the package-name argv (pipx-safe)."""
    import sys

    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    empty = tmp_path / "site-packages"
    empty.mkdir()
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: empty)
    assert install_layout.extra_install_args("duckdb") == [
        sys.executable,
        "-m",
        "pip",
        "install",
        "corpus-kb[duckdb]",
    ]


def test_extra_install_cwd_clone_is_checkout_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The clone cwd is the folder holding pyproject.toml."""
    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: tmp_path)
    assert install_layout.extra_install_cwd() == str(tmp_path)


def test_extra_install_cwd_none_when_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The installed layout needs no working directory."""
    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    empty = tmp_path / "site-packages"
    empty.mkdir()
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: empty)
    assert install_layout.extra_install_cwd() is None


def test_extra_install_args_agree_with_display_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The argv and the display form never disagree about editability."""
    monkeypatch.setattr(setup_assets, "_packaged_asset", lambda name: None)
    empty = tmp_path / "site-packages"
    empty.mkdir()
    monkeypatch.setattr(setup_assets, "_repo_root", lambda: empty)
    args = install_layout.extra_install_args("latechunk")
    command = install_layout.extra_install_command("latechunk")
    assert ("-e" in args) == ('-e "' in command)
