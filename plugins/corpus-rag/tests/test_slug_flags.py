"""``-p/--study-slug`` on the four back-compat verbs (#638 F13).

provision/use/raw-provision/backup standardized on the same flag the
other data verbs take; the positional stays accepted for old callers.
Own file because test_study_commands.py sits at its size-ratchet
ceiling. Offline by construction: the registry lives in a temp dir, the
backup seam is replaced.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

import cli_spec  # noqa: E402
import study_admin  # noqa: E402
import study_commands  # noqa: E402
import study_maintenance  # noqa: E402
import study_registry  # noqa: E402


@pytest.fixture(autouse=True)
def plugin_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path / "engine-state"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_SUPERUSER_DSN", raising=False)
    return tmp_path


def _registry_with(slug: str = "alpha", backend: str = "postgres") -> dict[str, Any]:
    registry = study_registry.empty_registry()
    study_registry.register_study(
        registry,
        slug,
        f"postgresql://corpus_user:pw@localhost:5432/corpus_kb_{slug}",
        8010,
        backend,
    )
    registry["active"] = slug
    study_registry.save_registry(registry)
    return registry


def test_study_slug_flag_parses_on_the_four_back_compat_verbs() -> None:
    """The flag parses on provision/use/raw-provision/backup and fills the slug."""
    for verb in ("provision", "use", "raw-provision", "backup"):
        args = cli_spec.parse_argv([verb, "-p", "alpha"])
        assert args.study_slug_flag == "alpha", verb
        study_commands.resolve_slug_arg(args)
        resolved = getattr(args, "slug", None) or getattr(args, "study_slug", None)
        assert resolved == "alpha", verb


def test_long_flag_parses_and_positional_still_accepted() -> None:
    """The long form works and the positional stays the back-compat form."""
    args = cli_spec.parse_argv(["use", "--study-slug", "alpha"])
    assert args.slug is None
    assert args.study_slug_flag == "alpha"
    positional = cli_spec.parse_argv(["use", "alpha"])
    assert positional.slug == "alpha"


def test_use_resolves_the_flag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``use -p alpha`` sets the active study like ``use alpha``."""
    _registry_with("alpha")
    args = cli_spec.parse_argv(["use", "-p", "alpha"])
    code = study_commands.cmd_use(args)
    out = capsys.readouterr().out
    assert code == 0
    assert "Active study: alpha" in out


def test_use_without_any_slug_answers_usage(capsys: pytest.CaptureFixture[str]) -> None:
    """Neither form given: an honest usage answer, exit 2."""
    namespace = type("NS", (), {"slug": None, "study_slug_flag": None})()
    code = study_commands.cmd_use(namespace)
    out = capsys.readouterr().out
    assert code == 2
    assert "study slug" in out


def test_provision_without_any_slug_answers_usage(capsys: pytest.CaptureFixture[str]) -> None:
    """``provision`` with neither form answers usage, exit 2."""
    namespace = type("NS", (), {"slug": None, "study_slug_flag": None, "project_id": None})()
    code = study_admin.cmd_provision(namespace)
    out = capsys.readouterr().out
    assert code == 2
    assert "study slug" in out


def test_backup_resolves_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """``backup -p alpha`` backs up the one master database (the slug is ignored)."""
    seen: dict[str, str] = {}

    def fake_backup(slug: str, study: dict, dest_dir: Path, keep: int = 0) -> int:
        seen["slug"] = slug
        return 0

    _registry_with("alpha")
    monkeypatch.setattr(study_maintenance, "_backup_duckdb", fake_backup)
    args = cli_spec.parse_argv(["backup", "-p", "alpha"])
    code = study_maintenance.cmd_backup(args)
    assert code == 0
    assert seen["slug"] == "master"
