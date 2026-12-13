"""Status tests for the served-study DuckDB lock (issue #638).

A served study's own server holds the DuckDB file lock, so the doctor
exits 3 on the lock probe. Status must answer ok when the holder PID is
the study's live server PID, and stay "not ok" for any other holder.
No test starts a server: subprocess and HTTP seams are replaced.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

import op_client  # noqa: E402
import study_commands  # noqa: E402
import study_locks  # noqa: E402
import study_registry  # noqa: E402
import study_server  # noqa: E402


@pytest.fixture(autouse=True)
def plugin_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path / "engine-state"))
    return tmp_path


class Args:
    def __init__(self, **kwargs: object) -> None:
        self.study_slug = None
        for key, value in kwargs.items():
            setattr(self, key, value)


def _registry_with(slug: str, backend: str, pid: object) -> dict:
    registry = study_registry.empty_registry()
    study_registry.register_study(registry, slug, f"postgresql://x/{slug}", 8010, backend)
    # Master model: the holder pid lives on the master row, so the view
    # carries it into the lock note.
    study_registry.master_row(registry)["pid"] = pid
    registry["active"] = slug
    study_registry.save_registry(registry)
    return registry


def _fake_completed(returncode: int, stdout: str = ""):
    return subprocess.CompletedProcess(["fake"], returncode, stdout, "")


def _lock_check(holder: int) -> dict:
    return {
        "name": "DuckDB file lock",
        "level": "FAIL",
        "detail": (
            "The file is locked. One process at a time may open a DuckDB "
            f"file. The holder is PID {holder}."
        ),
        "fix": "Stop the other program. Then run corpus-kb doctor again.",
    }


# --- holder_pid parsing ---------------------------------------------------------


def test_holder_pid_reads_the_doctor_check() -> None:
    report = json.dumps({"checks": [_lock_check(4242)]})
    assert study_locks.holder_pid(report) == 4242


def test_holder_pid_answers_none_without_the_check() -> None:
    assert study_locks.holder_pid(json.dumps({"checks": []})) is None
    assert study_locks.holder_pid("not json") is None
    assert study_locks.holder_pid("") is None


def test_holder_pid_answers_none_for_an_ok_lock() -> None:
    ok = {"name": "DuckDB file lock", "level": "OK", "detail": "writable"}
    assert study_locks.holder_pid(json.dumps({"checks": [ok]})) is None


# --- lock_note decision ---------------------------------------------------------


def test_lock_note_names_the_own_live_server(monkeypatch: pytest.MonkeyPatch) -> None:
    report = json.dumps({"checks": [_lock_check(4242)]})
    _registry_with("alpha", "duckdb", 4242)
    registry = study_registry.load_registry()
    # The view carries the holder pid from the master row.
    study = study_registry.study_view(registry, "alpha")
    monkeypatch.setattr(study_locks, "pid_alive", lambda pid: True)
    note = study_locks.lock_note(report, study)
    assert note is not None
    assert "(PID 4242)" in note
    assert "That is expected." in note


def test_lock_note_answers_none_for_a_foreign_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    report = json.dumps({"checks": [_lock_check(9999)]})
    _registry_with("alpha", "duckdb", 4242)
    registry = study_registry.load_registry()
    study = registry["studies"]["alpha"]
    monkeypatch.setattr(study_locks, "pid_alive", lambda pid: True)
    assert study_locks.lock_note(report, study) is None


def test_lock_note_answers_none_for_a_dead_server_row(monkeypatch: pytest.MonkeyPatch) -> None:
    report = json.dumps({"checks": [_lock_check(4242)]})
    _registry_with("alpha", "duckdb", 4242)
    registry = study_registry.load_registry()
    study = registry["studies"]["alpha"]
    monkeypatch.setattr(study_locks, "pid_alive", lambda pid: False)
    assert study_locks.lock_note(report, study) is None


def test_lock_note_answers_none_without_a_server_pid() -> None:
    report = json.dumps({"checks": [_lock_check(4242)]})
    _registry_with("alpha", "duckdb", None)
    registry = study_registry.load_registry()
    study = registry["studies"]["alpha"]
    assert study_locks.lock_note(report, study) is None


# --- cmd_status end to end (seams replaced) --------------------------------------


def test_status_ok_for_a_served_duckdb_study(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The study's own server holding the lock is expected (issue #638)."""
    _registry_with("alpha", "duckdb", 4242)
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(
        study_commands, "_run_doctor_json",
        lambda cli, slug, study: _fake_completed(3, json.dumps({"checks": [_lock_check(4242)]})),
    )
    monkeypatch.setattr(study_locks, "pid_alive", lambda pid: True)
    monkeypatch.setattr(study_server, "ensure_running", lambda cli, reg, slug, study: study)
    monkeypatch.setattr(
        op_client, "get_json",
        lambda url, timeout=120: {"documents": 1, "chunks": 2, "chunks_vectors": 2},
    )
    monkeypatch.setattr(op_client, "post_json", lambda url, payload, timeout=120: {"result": []})
    code = study_commands.cmd_status(Args())
    out = capsys.readouterr().out
    assert code == 0
    assert "(PID 4242)" in out
    assert "That is expected." in out
    assert "documents: 1" in out


def test_status_not_ok_when_another_process_holds_the_lock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A foreign holder PID keeps the unreachable verdict (issue #638)."""
    _registry_with("alpha", "duckdb", 4242)
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    foreign = json.dumps({"checks": [_lock_check(9999)]})
    monkeypatch.setattr(
        study_commands, "_run_doctor_json",
        lambda cli, slug, study: _fake_completed(3, foreign),
    )
    monkeypatch.setattr(study_locks, "pid_alive", lambda pid: True)
    called = {"ensure": False}
    monkeypatch.setattr(
        study_server, "ensure_running",
        lambda *a, **kw: called.__setitem__("ensure", True),
    )
    code = study_commands.cmd_status(Args())
    out = capsys.readouterr().out
    assert code == 1
    assert "not ok: the study database is unreachable." in out
    assert called["ensure"] is False
