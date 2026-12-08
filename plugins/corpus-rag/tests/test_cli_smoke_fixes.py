"""Smoke-fix pins (tracking issue #638): ask, migrate flags, provision --yes.

Covers the first live smoke findings: the ask op sends ``query=``, the
migrate memory flags run on Postgres only, and duckdb provision passes
``--yes`` when stdin is not a TTY. The degraded-mode trap pins live here
too: a models-stage provision failure prints start steps, not a cleanup
hint, and a codify degrade tells the user to retry instead of reading
like a refusal. Subprocess and op seams are replaced; no test starts a
server or touches a real database.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

import codify_commands  # noqa: E402
import codify_common  # noqa: E402
import study_admin  # noqa: E402
import study_commands  # noqa: E402
import study_query  # noqa: E402
import study_registry  # noqa: E402
import study_server  # noqa: E402


@pytest.fixture(autouse=True)
def plugin_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path / "engine-state"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_SUPERUSER_DSN", raising=False)
    return tmp_path


def _registry_with(slug: str, backend: str) -> None:
    registry = study_registry.empty_registry()
    study_registry.register_study(
        registry, slug, f"postgresql://corpus_user:pw@localhost:5432/corpus_kb_{slug}",
        8010, backend,
    )
    registry["active"] = slug
    study_registry.save_registry(registry)


def _fake_run(seen: dict, returncode: int = 0, stdout: str = "ok"):
    def fake_run(command, **kw):
        seen["command"] = list(command)
        seen["env"] = kw.get("env")
        return subprocess.CompletedProcess(["fake"], returncode, stdout, "")

    return type("S", (), {"run": staticmethod(fake_run)})


def test_ask_sends_query_to_the_engine_op(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Finding 1: the engine ask op takes ``query``; the plugin maps it."""
    _registry_with("alpha", "postgres")
    monkeypatch.setattr(
        study_commands, "scoped_study",
        lambda slug_arg, ensure_server=True: (
            "corpus-kb", "alpha", {"port": 8010, "database_url": "x", "backend": "postgres"}
        ),
    )
    seen: dict = {}

    def fake_run_op(cli, name, pairs, base_url, **kw):
        seen["op"] = name
        seen["pairs"] = list(pairs)
        return {"result": {"answer": "Two studies moved to duckdb."}}

    monkeypatch.setattr(study_query.op_runner, "run_op", fake_run_op)
    args = SimpleNamespace(question="What changed in 2024?", study_slug="alpha")
    code = study_query.cmd_ask(args)
    out = capsys.readouterr().out
    assert code == 0
    assert seen["op"] == "ask"
    assert seen["pairs"] == ["query=What changed in 2024?"]
    assert "Two studies moved to duckdb." in out


def test_migrate_postgres_keeps_the_memory_flags(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Finding 2 (postgres): heavy migrations still get the memory flags."""
    _registry_with("alpha", "postgres")
    monkeypatch.setenv(
        "CLAUDE_PLUGIN_OPTION_SUPERUSER_DSN", "postgresql://su:pw@localhost:5432/postgres"
    )
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(study_server, "stop_before", lambda *a, **kw: False)
    seen: dict = {}
    report = '{"applied_now": [], "pending": []}'
    monkeypatch.setattr(study_admin, "subprocess", _fake_run(seen, stdout=report))
    args = SimpleNamespace(all=False, reset_embeddings=False, study_slug=None, study_slug_flag=None)
    code = study_admin.cmd_migrate(args)
    assert code == 0
    assert "--work-mem" in seen["command"]
    assert "--maintenance-work-mem" in seen["command"]
    assert "alpha: applied now 0; pending 0." in capsys.readouterr().out


def test_migrate_duckdb_omits_the_memory_flags(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Finding 2 (duckdb): the engine rejects the Postgres-only flags."""
    _registry_with("alpha", "duckdb")
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(study_server, "stop_before", lambda *a, **kw: False)
    seen: dict = {}
    report = '{"applied_now": [], "pending": []}'
    monkeypatch.setattr(study_admin, "subprocess", _fake_run(seen, stdout=report))
    args = SimpleNamespace(all=False, reset_embeddings=False, study_slug=None, study_slug_flag=None)
    code = study_admin.cmd_migrate(args)
    assert code == 0
    assert "--work-mem" not in seen["command"]
    assert "--maintenance-work-mem" not in seen["command"]
    assert "alpha: applied now 0; pending 0." in capsys.readouterr().out


def test_provision_duckdb_appends_yes_without_a_tty(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Finding 3: scripted provision passes --yes so the prompt cannot hang."""
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    seen: dict = {}
    monkeypatch.setattr(study_admin, "subprocess", _fake_run(seen))
    args = SimpleNamespace(slug="alpha", backend="duckdb", project_id=None)
    code = study_admin.cmd_provision(args)
    out = capsys.readouterr().out
    assert code == 0
    assert seen["command"][:4] == ["corpus-kb", "setup", "--backend", "duckdb"]
    assert "--yes" in seen["command"]
    assert "study 'alpha' is ready" in out


def test_provision_keeps_the_prompt_for_a_tty(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Interactive provision stays prompted: no --yes on the engine call."""
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    seen: dict = {}
    monkeypatch.setattr(study_admin, "subprocess", _fake_run(seen))
    args = SimpleNamespace(slug="alpha", backend="duckdb", project_id=None)
    code = study_admin.cmd_provision(args)
    assert code == 0
    assert "--yes" not in seen["command"]
    assert "study 'alpha' is ready" in capsys.readouterr().out


def _provision_with_quickstart_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    steps: list[dict],
    exit_code: int,
) -> tuple[int, str]:
    """Run cmd_provision for postgres against a canned quickstart JSON."""
    monkeypatch.setattr(study_commands, "require_engine", lambda: "corpus-kb")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    report = json.dumps(
        {
            "status": "ok" if exit_code == 0 else "failed",
            "exit_code": exit_code,
            "adopted_dsn": "postgresql://corpus_user:pw@localhost:5432/corpus_kb_alpha",
            "steps": steps,
        }
    )
    seen: dict = {}
    monkeypatch.setattr(
        study_admin, "subprocess", _fake_run(seen, returncode=exit_code, stdout=report)
    )
    args = SimpleNamespace(slug="alpha", backend="postgres", project_id=None)
    code = study_admin.cmd_provision(args)
    return code, capsys.readouterr().out


def test_provision_models_down_prints_start_steps_not_cleanup_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A models-stage failure must never read like a data-destruction hint.

    The engine exits 0 with a FAIL models step (the degraded state
    serves), so the study registers and the output carries the start and
    pull steps. No "Cleanup:" line appears.
    """
    steps = [
        {"name": "preflight-ollama", "state": "FAIL", "detail": "Ollama unreachable"},
        {"name": "postgres", "state": "OK", "detail": "adopted"},
        {"name": "schema", "state": "OK", "detail": "6 migrations applied, 2 skipped"},
        {"name": "models", "state": "FAIL", "detail": "cannot check the models"},
    ]
    code, out = _provision_with_quickstart_json(monkeypatch, capsys, steps, exit_code=0)
    assert code == 0
    assert "study 'alpha' is ready" in out
    assert "Cleanup" not in out
    assert "DROP DATABASE" not in out
    assert "Start Ollama." in out
    assert "Then run: corpus-kb models pull <model> for each configured model." in out


def test_provision_database_failure_keeps_the_cleanup_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A database-stage failure still prints the cleanup hint, not pull steps."""
    steps = [
        {"name": "postgres", "state": "FAIL", "detail": "No reachable Postgres."},
        {"name": "models", "state": "OK", "detail": "All configured models are present"},
    ]
    code, out = _provision_with_quickstart_json(monkeypatch, capsys, steps, exit_code=1)
    assert code == 1
    assert "DROP DATABASE" in out
    assert "Start Ollama." not in out


def test_codify_load_codebook_degrade_tells_the_user_to_retry(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A retryable embed degrade is not 'the engine refused the codebook'.

    The degrade prints the retry line and exits 2; a real refusal keeps
    the envelope dump and exit 1.
    """
    _registry_with("alpha", "postgres")
    monkeypatch.setattr(
        study_commands, "scoped_study",
        lambda slug_arg, ensure_server=True: (
            "corpus-kb", "alpha", {"port": 8010, "database_url": "x", "backend": "postgres"}
        ),
    )
    book = {"codes": [{"code_id": "k1", "name": "Trust"}]}
    path = tmp_path / "codebook.json"
    path.write_text(json.dumps(book), encoding="utf-8")
    degrade = {
        "status": "error",
        "error": "OllamaEmbedder is degraded; embedding returned zero vectors",
        "error_type": "embedding_degraded",
        "retryable": True,
        "codes_embedded": 0,
    }

    def fake_run_op(cli, name, pairs, base_url, json_blob=None, **kw):
        return degrade

    monkeypatch.setattr(codify_common.op_runner, "run_op", fake_run_op)
    args = SimpleNamespace(codify_command="load-codebook", file=str(path), study_slug=None)
    code = codify_commands.cmd_codify(args)
    out = capsys.readouterr().out
    assert code == 2
    assert "The embedder is down. Start Ollama, then run the command again." in out
    assert "refused" not in out

    refusal = {"status": "error", "error": "schema rejected the codebook"}
    monkeypatch.setattr(codify_common.op_runner, "run_op", lambda *a, **kw: refusal)
    code = codify_commands.cmd_codify(args)
    out = capsys.readouterr().out
    assert code == 1
    assert "refused the codebook" in out
    assert "schema rejected the codebook" in out
