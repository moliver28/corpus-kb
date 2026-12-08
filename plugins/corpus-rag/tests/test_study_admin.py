"""Provision, migrate, and backup pins (split from test_study_commands).

The size ratchet caps the parent file (Law 7). Fake seams only; no server.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

import study_admin  # noqa: E402
import study_commands  # noqa: E402
import study_maintenance  # noqa: E402
import study_registry  # noqa: E402
import study_server  # noqa: E402


@pytest.fixture(autouse=True)
def plugin_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path / "engine-state"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_SUPERUSER_DSN", raising=False)


class Args:
    def __init__(self, **kwargs: object) -> None:
        self.study_slug = None
        for key, value in kwargs.items():
            setattr(self, key, value)


def _fake_completed(returncode: int, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(["fake"], returncode, stdout, stderr)


def _registry_with(slug: str = "alpha", backend: str = "postgres", pid: object = None) -> dict:
    registry = study_registry.empty_registry()
    study_registry.register_study(
        registry, slug, f"postgresql://corpus_user:pw@localhost:5432/corpus_kb_{slug}",
        8010, backend,
    )
    registry["studies"][slug]["pid"] = pid
    registry["active"] = slug
    study_registry.save_registry(registry)
    return registry


def test_provision_project_id_keeps_0_7_x_behavior(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    monkeypatch.setattr(
        study_admin, "cmd_raw_provision",
        lambda args: seen.update(slug=args.slug, project_id=args.project_id) or 0,
    )
    code = study_admin.cmd_provision(Args(slug="meeting-notes", project_id="p-1"))
    assert code == 0
    assert seen == {"slug": "meeting-notes", "project_id": "p-1"}


def test_provision_duckdb_registers_study(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: _fake_completed(0, stdout="ok")
    )
    code = study_admin.cmd_provision(Args(slug="Interview Study!", backend="duckdb"))
    out = capsys.readouterr().out
    assert code == 0
    registry = study_registry.load_registry()
    study = registry["studies"]["interview_study"]
    assert study["backend"] == "duckdb"
    assert study["database_url"].endswith("corpus_kb_interview_study.duckdb")
    assert study["port"] >= 8010
    assert "corpus-rag use interview_study" in out


def test_provision_failure_prints_cleanup_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: _fake_completed(1, stderr="connection refused")
    )
    code = study_admin.cmd_provision(Args(slug="alpha", backend="postgres"))
    out = capsys.readouterr().out
    assert code == 1
    assert "Cleanup:" in out
    assert "DROP DATABASE IF EXISTS corpus_kb_alpha" in out


def test_cleanup_hint_masks_the_superuser_dsn(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(
        "CLAUDE_PLUGIN_OPTION_SUPERUSER_DSN",
        "postgresql://su:s3kret@localhost:5432/postgres",
    )
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: _fake_completed(1, stderr="connection refused")
    )
    code = study_admin.cmd_provision(Args(slug="alpha", backend="postgres"))
    out = capsys.readouterr().out
    assert code == 1
    assert "s3kret" not in out
    assert "Cleanup:" in out
    assert "DROP DATABASE IF EXISTS corpus_kb_alpha" in out


def test_provision_postgres_moves_the_superuser_dsn_to_the_env(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The quickstart child gets the superuser DSN by env, never argv."""
    monkeypatch.setenv(
        "CLAUDE_PLUGIN_OPTION_SUPERUSER_DSN",
        "postgresql://su:s3kret@localhost:5432/postgres",
    )
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    seen: dict = {}

    def fake_run(command, **kw):
        seen["command"] = list(command)
        seen["env"] = kw["env"]
        return _fake_completed(0, stdout="ok")

    monkeypatch.setattr(
        study_admin, "subprocess", type("S", (), {"run": staticmethod(fake_run)})
    )
    code = study_admin.cmd_provision(Args(slug="alpha", backend="postgres"))
    out = capsys.readouterr().out
    assert code == 0
    assert "--superuser-dsn" not in seen["command"]
    assert "s3kret" not in " ".join(seen["command"])
    dsn = seen["env"]["CORPUS_KB_SUPERUSER_DSN"]
    assert dsn == "postgresql://su:s3kret@localhost:5432/postgres"
    assert "study 'alpha' is ready" in out


def test_migrate_postgres_moves_the_superuser_dsn_to_the_env(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(
        "CLAUDE_PLUGIN_OPTION_SUPERUSER_DSN",
        "postgresql://su:s3kret@localhost:5432/postgres",
    )
    _registry_with("alpha", backend="postgres")
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(study_server, "stop_before", lambda *a, **kw: False)
    seen: dict = {}

    def fake_run(command, **kw):
        seen["command"] = list(command)
        seen["env"] = kw["env"]
        return _fake_completed(0, stdout='{"applied_now": [], "pending": []}')

    monkeypatch.setattr(
        study_admin, "subprocess", type("S", (), {"run": staticmethod(fake_run)})
    )
    code = study_admin.cmd_migrate(Args(all=False, reset_embeddings=False))
    out = capsys.readouterr().out
    assert code == 0
    assert "--superuser-dsn" not in seen["command"]
    assert "s3kret" not in " ".join(seen["command"])
    dsn = seen["env"]["CORPUS_KB_SUPERUSER_DSN"]
    assert dsn == "postgresql://su:s3kret@localhost:5432/postgres"
    assert "alpha: applied now 0; pending 0." in out


def test_migrate_stops_duckdb_server_before_the_engine_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _registry_with("alpha", backend="duckdb", pid=99)
    order: list[str] = []
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(
        study_server, "stop_before",
        lambda slug, study, reason, grace=30: order.append(f"stop:{reason}") or True,
    )
    monkeypatch.setattr(
        study_admin, "subprocess",
        type("S", (), {
            "run": staticmethod(
                lambda command, **kw: order.append("migrate") or _fake_completed(
                    0, stdout='{"applied_now": [], "pending": []}'
                )
            )
        }),
    )
    code = study_admin.cmd_migrate(Args(all=False, reset_embeddings=False))
    out = capsys.readouterr().out
    assert code == 0
    assert order == ["stop:migrate", "migrate"]
    assert "alpha: applied now 0; pending 0." in out


def test_migrate_all_runs_each_study(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    registry = _registry_with("alpha")
    study_registry.register_study(
        registry, "beta", f"postgresql://x/{study_registry.database_name('beta')}", 8011, "postgres"
    )
    study_registry.save_registry(registry)
    runs: list[str] = []
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(study_server, "stop_before", lambda *a, **kw: False)
    monkeypatch.setattr(
        study_admin, "subprocess",
        type("S", (), {
            "run": staticmethod(
                lambda command, **kw: runs.append(kw["env"]["CORPUS_KB_DATABASE_URL"])
                or _fake_completed(0, stdout='{"applied_now": [], "pending": []}')
            )
        }),
    )
    code = study_admin.cmd_migrate(Args(all=True, reset_embeddings=False))
    assert code == 0
    assert len(runs) == 2
    assert any("corpus_kb_beta" in url for url in runs)


def test_backup_duckdb_copies_all_files_and_stops_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    registry = _registry_with("alpha", backend="duckdb", pid=99)
    study_registry.save_registry(registry)
    db_file = study_registry.duckdb_file("alpha")
    db_file.parent.mkdir(parents=True, exist_ok=True)
    db_file.write_bytes(b"db")
    Path(str(db_file) + ".wal").write_bytes(b"wal")
    Path(str(db_file) + ".events.db").write_bytes(b"events")
    order: list[str] = []
    monkeypatch.setattr(
        study_server, "stop_before",
        lambda slug, study, reason, grace=30: order.append(f"stop:{reason}") or True,
    )
    code = study_maintenance.cmd_backup(Args(study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert order == ["stop:backup"]
    backups = list((tmp_path / "data" / "backups" / "alpha").iterdir())
    assert len(backups) == 3
    assert "Restore:" in out
