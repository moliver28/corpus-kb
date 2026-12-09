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

import contextlib
import io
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


# ---------------------------------------------------------------------------
# Degraded ingest honesty (degraded-mode program, wave 2: R1-1, R1-2)
# ---------------------------------------------------------------------------


def _ingest_with_envelope(
    monkeypatch: pytest.MonkeyPatch, envelope: dict
) -> None:
    """Point cmd_ingest at a file path and one fake op envelope."""
    _registry_with("alpha", "postgres")
    monkeypatch.setattr(
        study_commands, "scoped_study",
        lambda slug_arg, ensure_server=True: (
            "corpus-kb", "alpha", {"port": 8010, "database_url": "x", "backend": "postgres"}
        ),
    )
    monkeypatch.setattr(study_query.op_runner, "run_op", lambda *a, **kw: envelope)


def test_ingest_partial_is_ok_with_gaps_not_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R1-1: a partial ingest stored its chunks, so it is not a failure.

    The status is ``partial`` and the output is the pinned gaps line with
    the chunk count. Exit code 0; no ``not ok`` line appears.
    """
    doc = tmp_path / "report.txt"
    doc.write_text("hello", encoding="utf-8")
    _ingest_with_envelope(
        monkeypatch,
        {"status": "partial", "chunk_count": 12, "entity_count": 5, "degraded": True},
    )
    code = study_query.cmd_ingest(SimpleNamespace(path=str(doc), study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert (
        "ok: ingested report.txt with gaps (chunks: 12). Some chunks have no vector." in out
    )
    assert "not ok" not in out


def test_ingest_degraded_notice_fires_for_any_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R1-2: the degraded notice is not bound to the success branch.

    It prints whenever the envelope says ``degraded`` — on a success and
    on a partial alike — and stays silent when the envelope is clean.
    """
    doc = tmp_path / "report.txt"
    doc.write_text("hello", encoding="utf-8")
    _ingest_with_envelope(
        monkeypatch,
        {"status": "success", "chunk_count": 3, "entity_count": 1, "degraded": True},
    )
    code = study_query.cmd_ingest(SimpleNamespace(path=str(doc), study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert "Some chunks have no vector (degraded). Run `corpus-rag reembed`." in out

    _ingest_with_envelope(
        monkeypatch,
        {"status": "success", "chunk_count": 3, "entity_count": 1, "degraded": False},
    )
    code = study_query.cmd_ingest(SimpleNamespace(path=str(doc), study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert "no vector" not in out

    _ingest_with_envelope(
        monkeypatch,
        {"status": "partial", "chunk_count": 2, "entity_count": 1, "degraded": True},
    )
    code = study_query.cmd_ingest(SimpleNamespace(path=str(doc), study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert "Run `corpus-rag reembed`." in out


# ---------------------------------------------------------------------------
# Degraded search and ask honesty (wave 2: R1-3, R1-4)
# ---------------------------------------------------------------------------


def test_search_degraded_line_needs_a_count(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R1-3: the producer's always-present dict must not read as degraded.

    ``{"count": 0, "reasons": []}`` is truthy, so the old dict-truthiness
    guard printed a degraded line on every healthy search. Now a healthy
    envelope prints none, and a count prints the excluded number.
    """
    healthy = {
        "result": [{"score": 0.9, "source": "a.txt", "chunk_id": "1", "snippet": "hello"}],
        "degraded_excluded": {"count": 0, "reasons": []},
    }
    with contextlib.redirect_stdout(io.StringIO()) as buffer:
        assert study_query._print_hits(healthy) == 0
    assert "Degraded" not in buffer.getvalue()

    excluded = {
        "result": [{"score": 0.9, "source": "a.txt", "chunk_id": "1", "snippet": "hello"}],
        "degraded_excluded": {"count": 2, "reasons": ["no-embedder"]},
    }
    with contextlib.redirect_stdout(io.StringIO()) as buffer:
        assert study_query._print_hits(excluded) == 0
    assert "Degraded (no-vector) chunks excluded: 2" in buffer.getvalue()


def test_ask_degraded_line_needs_a_count(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R1-4: the ask line keeps its pinned words but needs a count too."""
    _registry_with("alpha", "postgres")
    monkeypatch.setattr(
        study_commands, "scoped_study",
        lambda slug_arg, ensure_server=True: (
            "corpus-kb", "alpha", {"port": 8010, "database_url": "x", "backend": "postgres"}
        ),
    )
    healthy = {
        "result": {"answer": "It moved."},
        "degraded_excluded": {"count": 0, "reasons": []},
    }
    monkeypatch.setattr(study_query.op_runner, "run_op", lambda *a, **kw: healthy)
    code = study_query.cmd_ask(SimpleNamespace(question="q", study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert "skipped" not in out

    excluded = {
        "result": {"answer": "It moved."},
        "degraded_excluded": {"count": 2, "reasons": ["no-embedder"]},
    }
    monkeypatch.setattr(study_query.op_runner, "run_op", lambda *a, **kw: excluded)
    code = study_query.cmd_ask(SimpleNamespace(question="q", study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert "Some sources were skipped for missing vectors." in out


# ---------------------------------------------------------------------------
# Honesty reconciliation (adversarial review of wave 2)
# ---------------------------------------------------------------------------


def test_ingest_partial_without_missing_vectors_names_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A partial from a non-embed stage error must not claim missing vectors.

    The producer flips to ``partial`` on ANY stage error (result.py), so
    the gaps line only carries the no-vector claim when the envelope
    shows it: the degrade flag, or fewer stored vectors than chunks.
    """
    doc = tmp_path / "report.txt"
    doc.write_text("hello", encoding="utf-8")
    _ingest_with_envelope(
        monkeypatch,
        {
            "status": "partial",
            "chunk_count": 12,
            "entity_count": 5,
            "degraded": False,
            "pg_chunk_total": 12,
            "pg_vector_count": 12,
        },
    )
    code = study_query.cmd_ingest(SimpleNamespace(path=str(doc), study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert "ok: ingested report.txt with gaps (chunks: 12)." in out
    assert "no vector" not in out

    _ingest_with_envelope(
        monkeypatch,
        {
            "status": "partial",
            "chunk_count": 12,
            "entity_count": 5,
            "degraded": False,
            "pg_chunk_total": 12,
            "pg_vector_count": 10,
        },
    )
    code = study_query.cmd_ingest(SimpleNamespace(path=str(doc), study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert "Some chunks have no vector." in out


def test_since_ledger_counts_partial_as_ingested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One document is one unit: partial rows are ingested, errors fail.

    Stage-error lists do not stack extra failed units, so one partial
    with two recorded stage errors counts as one ingested document.
    """
    folder = tmp_path / "docs"
    folder.mkdir()
    _registry_with("alpha", "postgres")
    monkeypatch.setattr(
        study_commands, "scoped_study",
        lambda slug_arg, ensure_server=True: (
            "corpus-kb", "alpha", {"port": 8010, "database_url": "x", "backend": "postgres"}
        ),
    )
    monkeypatch.setattr(
        study_query.op_runner, "run_op",
        lambda *a, **kw: {
            "status": "success",
            "results": [
                {"status": "success"},
                {"status": "partial"},
                {"status": "error"},
            ],
            "errors": ["stage-a broke", "stage-b broke"],
        },
    )
    code = study_query.cmd_ingest(SimpleNamespace(path=str(folder), study_slug="alpha"))
    assert code == 0
    since = json.loads(
        (tmp_path / "data" / "since_status.json").read_text(encoding="utf-8")
    )
    assert since == {"ingested": 2, "failed": 1}


def test_ingest_directory_prints_walk_totals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A walk envelope prints walk totals, never per-file ``None`` counts."""
    folder = tmp_path / "docs"
    folder.mkdir()
    _registry_with("alpha", "postgres")
    monkeypatch.setattr(
        study_commands, "scoped_study",
        lambda slug_arg, ensure_server=True: (
            "corpus-kb", "alpha", {"port": 8010, "database_url": "x", "backend": "postgres"}
        ),
    )
    monkeypatch.setattr(
        study_query.op_runner, "run_op",
        lambda *a, **kw: {
            "status": "success",
            "files_processed": 3,
            "total_documents": 2,
            "total_entities": 7,
            "results": [{"status": "success"}, {"status": "partial"},
                        {"status": "error"}],
            "skipped": ["notes.exe (unsupported extension)"],
        },
    )
    code = study_query.cmd_ingest(SimpleNamespace(path=str(folder), study_slug="alpha"))
    out = capsys.readouterr().out
    assert code == 0
    assert "(files: 3, documents: 2, entities: 7, skipped: 1)." in out
    assert "chunks: None" not in out


def test_search_degraded_note_reads_reasons_too(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A reasons-only impairment prints; a clean envelope stays silent.

    The producer documents an impairment with count 0 (query_integrity):
    the vector arm was impaired but nothing was excluded. The note says
    so instead of going quiet. An empty degraded search still prints the
    note after ``No matches.``.
    """
    impaired = {
        "result": [{"score": 0.9, "source": "a.txt", "chunk_id": "1", "snippet": "hi"}],
        "degraded_excluded": {"count": 0, "reasons": ["zero-query-embedding"]},
    }
    with contextlib.redirect_stdout(io.StringIO()) as buffer:
        assert study_query._print_hits(impaired) == 0
    assert "Search ran degraded (zero-query-embedding); nothing was left out." in (
        buffer.getvalue()
    )

    empty_degraded = {
        "result": [],
        "degraded_excluded": {"count": 3, "reasons": ["no-embedder"]},
    }
    with contextlib.redirect_stdout(io.StringIO()) as buffer:
        assert study_query._print_hits(empty_degraded) == 0
    assert "No matches." in buffer.getvalue()
    assert "Degraded (no-vector) chunks excluded: 3" in buffer.getvalue()


def test_similar_unavailable_prints_reason_and_remedy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The abstain envelope names the reason and remedy, not "No matches."."""
    abstain = {
        "status": "unavailable",
        "reason": "the seed chunk has no usable stored vector",
        "remedy": "Start Ollama, then run: corpus-kb ingest --reembed",
        "result": [],
    }
    with contextlib.redirect_stdout(io.StringIO()) as buffer:
        assert study_query._print_hits(abstain) == 0
    out = buffer.getvalue()
    assert "not available: the seed chunk has no usable stored vector" in out
    assert "remedy: Start Ollama" in out
    assert "No matches." not in out
