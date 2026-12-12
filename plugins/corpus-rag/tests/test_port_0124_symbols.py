"""Port 0.12.4 symbol table pins (issue #742), one test per table row.

The table rows name the patched plugin symbols. The bundled-engine
rows (engine_install BUNDLED_EXTRAS, _sync_command, ensure_bundled)
stay out by the documented deviation: the engine installs from the
repository tag instead. Stdlib only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PLUGIN = str(Path(__file__).resolve().parents[1])
if PLUGIN not in sys.path:
    sys.path.insert(0, PLUGIN)

import codify_common  # noqa: E402
import engine_install  # noqa: E402
import hook_session  # noqa: E402
import op_runner  # noqa: E402
import preflight  # noqa: E402
import setup_commands  # noqa: E402
import setup_controls  # noqa: E402
import setup_journal  # noqa: E402
import setup_questions  # noqa: E402
import setup_steps  # noqa E402
import study_config  # noqa: E402


def _plugin_data(tmp_path: Path, monkeypatch) -> Path:
    data = tmp_path / "plugin-data"
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(data))
    return data


# --- preflight.py: C:run ---------------------------------------------------


def test_preflight_run_reports_hard_rows_with_fixes(tmp_path: Path, monkeypatch) -> None:
    _plugin_data(tmp_path, monkeypatch)
    monkeypatch.setattr(preflight.engine_paths, "engine_root", lambda root=None: None)
    monkeypatch.setattr(preflight.engine_paths, "engine_cli", lambda root=None: None)
    report = preflight.run("duckdb")
    assert {"hard", "soft"} <= set(report)
    failed = {row["name"] for row in report["hard"] if not row["ok"]}
    assert "engine root" in failed
    for row in report["hard"]:
        if not row["ok"]:
            assert row["fix"], row


# --- setup_commands.py: C:_off_folder --------------------------------------


def test_off_folder_marks_folder_disabled(tmp_path: Path, monkeypatch) -> None:
    _plugin_data(tmp_path, monkeypatch)
    marker = tmp_path / ".claude"
    marker.mkdir()
    (marker / "corpus.json").write_text('{"slug": "proj-a"}', encoding="utf-8")
    lines = setup_commands._off_folder(tmp_path)
    assert "- .claude/corpus.json set enabled: false" in lines
    saved = json.loads((marker / "corpus.json").read_text(encoding="utf-8"))
    assert saved["enabled"] is False


# --- setup_controls.py: C:cmd_pause -----------------------------------------


def test_cmd_pause_sets_enabled_false(tmp_path: Path, monkeypatch, capsys) -> None:
    _plugin_data(tmp_path, monkeypatch)
    marker = tmp_path / ".claude"
    marker.mkdir()
    (marker / "corpus.json").write_text('{"slug": "proj-a"}', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert setup_controls.cmd_pause(None) == 0
    saved = json.loads((marker / "corpus.json").read_text(encoding="utf-8"))
    assert saved["enabled"] is False
    out = capsys.readouterr().out
    assert "master server keeps running" in out


# --- setup_journal.py: C:STEP_ORDER -----------------------------------------


def test_step_order_is_master_model_order() -> None:
    assert setup_journal.STEP_ORDER == ("engine", "database", "allow_rules", "engine_override", "config")


# --- setup_questions.py: C:study_question, C:backend_question ---------------


def test_study_question_slug_and_backend_question_duckdb_only() -> None:
    q = setup_questions.study_question("My Folder")
    assert q["question"].startswith("What is the project name")
    labels = [o["label"] for o in q["options"]]
    assert labels[0] == "my_folder"
    assert "Other" in labels
    b = setup_questions.backend_question()
    assert [o["label"] for o in b["options"]] == ["duckdb"]


# --- setup_steps.py: N:step_engine, C:RUNNERS --------------------------------


def test_runners_match_step_order_and_engine_runner_uses_run_ensure(
    tmp_path: Path, monkeypatch
) -> None:
    assert set(setup_steps.RUNNERS) == set(setup_journal.STEP_ORDER)
    seen: dict[str, object] = {}

    def fake_ensure() -> str:
        seen["called"] = True
        return "ok: engine present."

    import engine_install

    monkeypatch.setattr(engine_install, "run_ensure", fake_ensure)
    row = setup_steps.step_engine(tmp_path, {"slug": "proj-a"})
    assert seen["called"] is True
    assert row == {"message": "ok: engine present."}


# --- engine_install.py: C:plugin_repo_url, C:run_ensure (N rows are the
# --- documented bundled-engine deviation: those symbols stay out) -----------


def test_plugin_repo_url_prefers_env_then_manifest_repository(
    tmp_path: Path, monkeypatch
) -> None:
    _plugin_data(tmp_path, monkeypatch)
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_ENGINE_REPO", raising=False)
    url = engine_install.plugin_repo_url()
    assert url == "https://github.com/moliver28/corpus-kb"
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_ENGINE_REPO", "https://example.com/priv.git")
    assert engine_install.plugin_repo_url() == "https://example.com/priv.git"
    # The bundled-engine symbols stay out by the documented deviation.
    assert not hasattr(engine_install, "ensure_bundled")
    assert not hasattr(engine_install, "BUNDLED_EXTRAS")
    assert not hasattr(engine_install, "_sync_command")


def test_run_ensure_uses_engine_pin_without_clone(tmp_path: Path, monkeypatch) -> None:
    _plugin_data(tmp_path, monkeypatch)
    pin = tmp_path / "engine"
    pin.mkdir()
    monkeypatch.setenv("CORPUS_KB_REPO", str(pin))
    message = engine_install.run_ensure()
    assert message.startswith("ok: using the engine at")
    assert not (tmp_path / "plugin-data" / "engines").exists()


# --- cli_spec.py: C:build_parser --------------------------------------------


def test_build_parser_keeps_study_slug_flags() -> None:
    from cli_spec import build_parser

    parser = build_parser()
    # The op pairs positional ends the flag-value zone: -p goes before the
    # name or after the pairs (cli_spec._OP_FLAGS_WITH_VALUE note).
    argv = ["op", "query_sql", "sql=SELECT-1", "-p", "proj-a"]
    args = parser.parse_args(argv)
    assert args.name == "query_sql"
    assert args.study_slug == "proj-a"
    assert args.pairs == ["sql=SELECT-1"]
    form = ["op", "query_sql", "sql=SELECT-1", "--study-slug=proj-a"]
    parsed = parser.parse_args(form)
    assert parsed.study_slug == "proj-a"


# --- codify_common.py: C:send ------------------------------------------------


def test_send_passes_project_id_from_study(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_run_op(cli, name, pairs, base_url, json_blob=None, project_id=None):
        seen["project_id"] = project_id
        seen["name"] = name
        return {"status": "success"}

    monkeypatch.setattr(codify_common.op_runner, "run_op", fake_run_op)
    study = {"port": 8010, "project_id": "pid-1"}
    out = codify_common.send("corpus-kb", "query_sql", ["sql=SELECT 1"], study)
    assert out == {"status": "success"}
    assert seen["project_id"] == "pid-1"
    assert seen["name"] == "query_sql"


# --- hook_session.py: C:fetch_counts, C:study_block --------------------------


def test_fetch_counts_scoped_project_uses_scope_query(monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_get(url: str, timeout: int = 30) -> dict:
        seen["url"] = url
        return {"documents": 3}

    monkeypatch.setattr(hook_session, "probe_connect", lambda port: True)
    monkeypatch.setattr(hook_session.op_client, "get_json", fake_get)
    study = {"port": 8010, "slug": "proj-a"}
    counts = hook_session.fetch_counts(study)
    assert counts == {"documents": 3, "last_ingest": None}
    assert seen["url"].endswith("/api/stats?scope=proj-a")


def test_study_block_lists_master_study_lines(tmp_path: Path, monkeypatch) -> None:
    _plugin_data(tmp_path, monkeypatch)
    registry = {"studies": {"proj-a": {"slug": "proj-a"}}}

    class FS:
        slug = "proj-a"
        root = tmp_path
        data: dict = {}

    monkeypatch.setattr(hook_session.study_registry, "load_registry", lambda: registry)
    block = hook_session.study_block(FS())
    assert "Study: proj-a" in block
    assert hook_session.EVIDENCE_RULES[-1] in block
    assert hook_session.SKILL_LIST in block


# --- op_runner.py: _STAMP_FILES, _engine_stamp, _inventory_cache_path,
# --- load_inventory, _load_inventory_uncached, scope_args, run_op ---------


def test_stamp_files_and_inventory_cache_path(tmp_path: Path, monkeypatch) -> None:
    assert op_runner._STAMP_FILES == ("uv.lock", "src/corpus_kb/surface_registry.py")
    data = _plugin_data(tmp_path, monkeypatch)
    path = op_runner._inventory_cache_path("corpus-kb")
    assert path.parent == data
    import hashlib

    key = hashlib.sha256(b"corpus-kb").hexdigest()[:12]
    assert path.name == f"ops-inventory-{key}.json"


def test_engine_stamp_none_without_root_and_joins_stats(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(op_runner.engine_paths, "engine_root", lambda root=None: None)
    assert op_runner._engine_stamp() is None
    root = tmp_path / "engine"
    (root / "src/corpus_kb").mkdir(parents=True)
    (root / "uv.lock").write_text("lock", encoding="utf-8")
    (root / "src/corpus_kb/surface_registry.py").write_text("x = 1", encoding="utf-8")
    monkeypatch.setattr(op_runner.engine_paths, "engine_root", lambda root=None, _r=root: _r)
    stamp = op_runner._engine_stamp()
    assert stamp is not None
    assert stamp.startswith("uv.lock:") and "surface_registry.py:" in stamp


def test_load_inventory_cache_hit_and_stale_stamp(tmp_path: Path, monkeypatch) -> None:
    data = _plugin_data(tmp_path, monkeypatch)
    path = op_runner._inventory_cache_path("corpus-kb")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"stamp": "s1", "inventory": {"operations": [{"name": "a"}]}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(op_runner, "_engine_stamp", lambda: "s1")
    rows = op_runner.load_inventory("corpus-kb")
    assert [row["name"] for row in rows["operations"]] == ["a"]
    # A stale stamp forces the uncached read.
    monkeypatch.setattr(op_runner, "_engine_stamp", lambda: "s2")
    monkeypatch.setattr(
        op_runner, "_load_inventory_uncached", lambda cli: {"operations": [{"name": "b"}]}
    )
    rows = op_runner.load_inventory("corpus-stamp")
    assert [row["name"] for row in rows["operations"]] == ["b"]


def test_load_inventory_uncached_raises_on_bad_exit(monkeypatch) -> None:
    import subprocess

    def fake_run(*a, **k):
        return subprocess.CompletedProcess([], 2, stdout="", stderr="boom")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(op_runner.OpError):
        op_runner._load_inventory_uncached("corpus-kb")


def test_scope_args_covers_project_ids_and_project_id() -> None:
    ids_row = {"params": [{"name": "q"}, {"name": "project_ids"}]}
    id_row = {"params": [{"name": "project_id"}]}
    plain_row = {"params": [{"name": "q"}]}
    assert op_runner.scope_args(ids_row, {"q": 1}, "pid") == {"q": 1, "project_ids": ["pid"]}
    assert op_runner.scope_args(id_row, {}, "pid") == {"project_id": "pid"}
    # A caller-set arg wins; an op without scope params is untouched.
    assert op_runner.scope_args(id_row, {"project_id": "mine"}, "pid") == {"project_id": "mine"}
    assert op_runner.scope_args(plain_row, {"q": 1}, "pid") == {"q": 1}
    assert op_runner.scope_args(plain_row, {"q": 1}, None) == {"q": 1}


def test_run_op_scopes_and_sends(monkeypatch) -> None:
    inventory = {
        "operations": [
            {
                "name": "project_list",
                "params": [{"name": "tenant_id"}, {"name": "project_id"}],
                "surfaces": [{"kind": "http", "route": "/api/project/list", "method": "POST"}],
            }
        ]
    }
    seen: dict[str, object] = {}

    def fake_request(url: str, method: str = "GET", payload: object = None, **k) -> dict:
        seen["url"] = url
        seen["payload"] = payload
        return {"result": {}}

    monkeypatch.setattr(op_runner.op_client, "request_json", fake_request)
    out = op_runner.run_op(
        "corpus-kb",
        "project_list",
        [],
        "http://127.0.0.1:8010",
        inventory=inventory,
        project_id="pid-9",
    )
    assert isinstance(out, dict)
    assert seen["url"] == "http://127.0.0.1:8010/api/project/list"
    assert seen["payload"] == {"project_id": "pid-9"}


# --- study_config.py: DEFAULT_BACKEND_DEFAULT, MASTER_DATABASE_DEFAULT,
# --- MASTER_SLUG, master_database, default_backend, socket_path, study_env --


def test_study_config_master_constants_and_socket(tmp_path: Path, monkeypatch) -> None:
    data = _plugin_data(tmp_path, monkeypatch)
    assert study_config.DEFAULT_BACKEND_DEFAULT == "duckdb"
    assert study_config.MASTER_DATABASE_DEFAULT == "corpus_kb_master"
    assert study_config.MASTER_SLUG == "master"
    assert study_config.default_backend() == "duckdb"
    assert study_config.socket_path("anything") == data / "sockets" / "master.sock"
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_MASTER_DATABASE", "custom-db")
    assert study_config.master_database() == "custom-db"
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_MASTER_DATABASE")
    assert study_config.master_database() == "corpus_kb_master"


def test_study_env_sets_master_socket_and_database_url(tmp_path: Path, monkeypatch) -> None:
    _plugin_data(tmp_path, monkeypatch)
    env = study_config.study_env(
        "proj-a", {"database_url": "duckdb:///x.duckdb", "backend": "duckdb"}
    )
    assert env["CORPUS_KB_DATABASE_URL"] == "duckdb:///x.duckdb"
    assert env["CORPUS_KB_DATABASE_BACKEND"] == "duckdb"
    assert env["CORPUS_KB_SOCKET_PATH"].endswith("master.sock")
