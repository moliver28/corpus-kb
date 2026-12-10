"""Tests for the ``corpus-kb quickstart`` machine, write-back, and CLI.

All Ollama/Postgres/Docker/subprocess work is faked through
QuickstartDeps; the CLI tests monkeypatch ``cli_quickstart.build_deps``.
Offline: no real Ollama, no Postgres, no Docker, no pulls.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from typer.testing import CliRunner

from corpus_kb._setup.db_provision import DsnParts, PgProbe
from corpus_kb._setup.quickstart import QuickstartRunner
from corpus_kb._setup.quickstart_types import (
    QuickstartDeps,
    QuickstartOptions,
    StepResult,
    model_present,
    runtime_dsn,
)
from corpus_kb._setup.schema_apply import SchemaApplyResult
from corpus_kb.cli import app

runner = CliRunner()

DSN_5433 = "postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb"
DSN_5432 = "postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb"
SUPER_DSN = "postgresql://postgres:postgres@localhost:5432/postgres"

CONFIG: dict[str, object] = {
    "database": {"connection_string": DSN_5433},
    "embedding": {"model": "m-emb", "base_url": "http://localhost:11434"},
    "judge": {"model": "m-judge"},
    "retrieval": {"self_query": {"model": "m-sq"}},
    "ingest": {"contextualize": {"model": "m-ctx"}},
    "reranking": {"model": "rr:model"},
}
ALL_MODELS = {"m-emb", "m-judge", "m-sq", "m-ctx", "rr:model"}


def _step(steps: list[StepResult], name: str) -> StepResult:
    found = [s for s in steps if s.name == name]
    assert found, f"step {name} missing from {[s.name for s in steps]}"
    return found[-1]


@dataclass
class FakeStack:
    """Every collaborator the machine needs, recording what it was given."""

    probes: dict[str, PgProbe] = field(default_factory=dict)
    docker: bool = False
    present: set[str] = field(default_factory=lambda: set(ALL_MODELS))
    pull_rc: int = 0
    ollama_up: bool = True
    provisioned: list[tuple[str, str]] = field(default_factory=list)
    extended: list[tuple[str, str]] = field(default_factory=list)
    extension_error: str | None = None
    applied: list[str] = field(default_factory=list)
    schema_error: str | None = None
    written: list[str] = field(default_factory=list)
    pulled: list[str] = field(default_factory=list)
    env_dsns: list[str] = field(default_factory=list)
    doctor_calls: list[dict[str, object]] = field(default_factory=list)

    def deps(self, config: dict[str, object]) -> QuickstartDeps:
        return QuickstartDeps(
            config=config,
            ollama_get=self._ollama_get,
            pg_probe=self._pg_probe,
            docker_available=lambda: self.docker,
            provision=self._provision,
            ensure_extensions=self._ensure_extensions,
            apply_schema=self._apply_schema,
            write_dsn=self._write_dsn,
            pull_model=self._pull_model,
            run_doctor=self._run_doctor,
            set_env_dsn=self._set_env,
        )

    async def _ollama_get(self, _base_url: str, path: str):
        if not self.ollama_up:
            return None
        if path == "/api/version":
            return 200, {"version": "0.6.9"}
        return 200, {"models": [{"name": name} for name in sorted(self.present)]}

    async def _pg_probe(self, dsn: str) -> PgProbe:
        return self.probes.get(dsn, PgProbe(False, f"no listener for {dsn}"))

    async def _provision(self, superuser: str, parts: DsnParts) -> str:
        self.provisioned.append((superuser, parts.database))
        self.probes = {key: PgProbe(True, "up after provisioning") for key in self.probes}
        return f"created role {parts.user}; created database {parts.database}"

    async def _ensure_extensions(self, superuser: str, parts: DsnParts) -> str:
        if self.extension_error is not None:
            raise RuntimeError(self.extension_error)
        self.extended.append((superuser, parts.database))
        return f"created the vector extension in {parts.database}"

    async def _apply_schema(self, dsn: str) -> SchemaApplyResult:
        if self.schema_error is not None:
            raise RuntimeError(self.schema_error)
        self.applied.append(dsn)
        return SchemaApplyResult(
            applied=["001_corpus_schema.sql"],
            skipped=["004_enable_age.sql", "005_enable_pgml.sql"],
        )

    def _write_dsn(self, dsn: str) -> str:
        self.written.append(dsn)
        return f"wrote config.yaml ({dsn})"

    def _pull_model(self, model: str) -> int:
        self.pulled.append(model)
        return self.pull_rc

    async def _run_doctor(self, config: dict[str, object]) -> int:
        self.doctor_calls.append(config)
        return 0

    def _set_env(self, dsn: str) -> None:
        self.env_dsns.append(dsn)


def _run_machine(stack: FakeStack, **opt_kwargs) -> QuickstartRunner:
    machine = QuickstartRunner(QuickstartOptions(**opt_kwargs), stack.deps(dict(CONFIG)))
    asyncio.run(machine.run())
    return machine


# ---------------------------------------------------------------------------
# The step machine
# ---------------------------------------------------------------------------


def test_happy_path_configured_dsn_reachable() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")})
    result = _run_machine(stack)
    assert result.outcome.exit_code == 0
    assert result.outcome.adopted_dsn == DSN_5433
    assert _step(result.outcome.steps, "preflight-ollama").state == "OK"
    assert "0.6.9" in _step(result.outcome.steps, "preflight-ollama").detail
    assert _step(result.outcome.steps, "preflight-postgres").state == "OK"
    assert _step(result.outcome.steps, "postgres").state == "OK"
    assert _step(result.outcome.steps, "schema").state == "OK"
    assert stack.applied == [DSN_5433]
    # The configured DSN already matches: write-back skips.
    assert _step(result.outcome.steps, "write-back").state == "SKIP"
    assert stack.written == []
    assert _step(result.outcome.steps, "models").state == "OK"
    assert stack.pulled == []
    assert stack.env_dsns == [DSN_5433]
    assert stack.doctor_calls and stack.doctor_calls[-1]["database"] == {
        "backend": "postgres",
        "connection_string": DSN_5433,
    }


def test_fallback_adopts_localhost_5432_and_writes_back() -> None:
    stack = FakeStack(
        probes={DSN_5433: PgProbe(False, "connection refused"), DSN_5432: PgProbe(True, "up")}
    )
    result = _run_machine(stack)
    assert result.outcome.exit_code == 0
    assert result.outcome.adopted_dsn == DSN_5432
    postgres = _step(result.outcome.steps, "postgres")
    assert postgres.state == "OK"
    assert "5432" in postgres.detail
    assert _step(result.outcome.steps, "write-back").state == "FIX"
    assert stack.written == [DSN_5432]


def test_no_write_leaves_config_untouched() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(False, "refused"), DSN_5432: PgProbe(True, "up")})
    result = _run_machine(stack, no_write=True)
    assert result.outcome.adopted_dsn == DSN_5432
    assert _step(result.outcome.steps, "write-back").state == "SKIP"
    assert stack.written == []


def test_docker_offer_prints_setup_command_but_fails() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(False, "connection refused")}, docker=True)
    result = _run_machine(stack)
    assert result.outcome.exit_code == 1
    postgres = _step(result.outcome.steps, "postgres")
    assert postgres.state == "FAIL"
    assert any("corpus-kb setup" in line for line in postgres.extra)
    assert stack.applied == []
    assert stack.written == []


def test_no_docker_hints_install_or_superuser() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(False, "connection refused")}, docker=False)
    result = _run_machine(stack)
    assert result.outcome.exit_code == 1
    postgres = _step(result.outcome.steps, "postgres")
    assert any("--superuser-dsn" in line for line in postgres.extra)


def test_missing_database_provisions_via_superuser() -> None:
    stack = FakeStack(
        probes={
            DSN_5433: PgProbe(False, 'database "corpus_kb" does not exist', database_missing=True)
        }
    )
    result = _run_machine(stack, superuser_dsn=SUPER_DSN)
    assert result.outcome.exit_code == 0
    assert stack.provisioned == [(SUPER_DSN, "corpus_kb")]
    assert _step(result.outcome.steps, "provision").state == "FIX"
    assert result.outcome.adopted_dsn == DSN_5433
    assert stack.applied == [DSN_5433]


def test_env_superuser_dsn_provisions_without_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The env var provisions when --superuser-dsn is absent (issue #364)."""
    stack = FakeStack(
        probes={
            DSN_5433: PgProbe(False, 'database "corpus_kb" does not exist', database_missing=True)
        }
    )
    monkeypatch.setenv("CORPUS_KB_SUPERUSER_DSN", SUPER_DSN)
    result = _run_machine(stack)
    assert result.outcome.exit_code == 0
    assert stack.provisioned == [(SUPER_DSN, "corpus_kb")]
    assert result.outcome.adopted_dsn == DSN_5433


def test_flag_superuser_dsn_beats_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicit --superuser-dsn wins over the env var."""
    stack = FakeStack(
        probes={
            DSN_5433: PgProbe(False, 'database "corpus_kb" does not exist', database_missing=True)
        }
    )
    monkeypatch.setenv("CORPUS_KB_SUPERUSER_DSN", "postgresql://other@localhost/other")
    result = _run_machine(stack, superuser_dsn=SUPER_DSN)
    assert result.outcome.exit_code == 0
    assert stack.provisioned == [(SUPER_DSN, "corpus_kb")]


def test_auth_failure_provisions_too() -> None:
    stack = FakeStack(
        probes={DSN_5433: PgProbe(False, "password authentication failed", auth_failed=True)}
    )
    result = _run_machine(stack, superuser_dsn=SUPER_DSN)
    assert result.outcome.exit_code == 0
    assert stack.provisioned == [(SUPER_DSN, "corpus_kb")]
    assert result.outcome.adopted_dsn == DSN_5433


def test_unprovisionable_failure_has_no_provision_step() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(False, "connection refused")})
    result = _run_machine(stack, superuser_dsn=SUPER_DSN)
    assert result.outcome.exit_code == 1
    assert stack.provisioned == []
    assert all(step.name != "provision" for step in result.outcome.steps)


def test_explicit_dsn_is_probed_and_adopted() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up"), DSN_5432: PgProbe(True, "up")})
    result = _run_machine(stack, dsn=DSN_5432)
    assert result.outcome.adopted_dsn == DSN_5432
    assert stack.applied == [DSN_5432]
    assert stack.written == [DSN_5432]


def test_schema_failure_fails_the_run() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")}, schema_error="boom")
    result = _run_machine(stack)
    assert result.outcome.exit_code == 1
    assert _step(result.outcome.steps, "schema").state == "FAIL"


# ---------------------------------------------------------------------------
# The vector-extension pre-grant (#534 D3)
# ---------------------------------------------------------------------------


def test_pre_grant_runs_before_schema_apply() -> None:
    """The superuser extension grant lands before the schema needs it (#534 D3)."""
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")})
    result = _run_machine(stack, superuser_dsn=SUPER_DSN)
    assert result.outcome.exit_code == 0
    assert stack.extended == [(SUPER_DSN, "corpus_kb")]
    assert stack.applied == [DSN_5433]
    order = [step.name for step in result.outcome.steps]
    assert order.index("vector-extension") < order.index("schema")
    assert _step(result.outcome.steps, "vector-extension").state == "FIX"


def test_pre_grant_skips_without_superuser_dsn() -> None:
    """No superuser DSN: the step is an honest SKIP and the schema still applies."""
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")})
    result = _run_machine(stack)
    assert result.outcome.exit_code == 0
    assert stack.extended == []
    assert stack.applied == [DSN_5433]
    grant = _step(result.outcome.steps, "vector-extension")
    assert grant.state == "SKIP"
    assert grant.gates_exit is False


def test_pre_grant_failure_stops_before_schema_apply() -> None:
    """A failed superuser grant names the extension and never runs the schema."""
    stack = FakeStack(
        probes={DSN_5433: PgProbe(True, "up")}, extension_error="extension vector not available"
    )
    result = _run_machine(stack, superuser_dsn=SUPER_DSN)
    assert result.outcome.exit_code == 1
    assert stack.extended == []
    assert stack.applied == []
    grant = _step(result.outcome.steps, "vector-extension")
    assert grant.state == "FAIL"
    assert "vector" in grant.detail
    assert all(step.name != "schema" for step in result.outcome.steps)


def test_ollama_down_fails_preflight_but_not_everything() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")}, ollama_up=False)
    result = _run_machine(stack)
    assert _step(result.outcome.steps, "preflight-ollama").state == "FAIL"
    assert "ollama serve" in _step(result.outcome.steps, "preflight-ollama").detail
    assert _step(result.outcome.steps, "models").state == "FAIL"
    # New exit table: a models FAIL is a degrade, not a crash. The
    # database provisioned and lexical-only search serves, so exit 0.
    assert result.outcome.exit_code == 0


def test_models_step_probe_fail_prints_start_ollama_steps_and_never_pulls() -> None:
    """F2(c) Law 3 at the quickstart site: no /api/tags answer, zero pulls.

    The models step names the fix (start Ollama, one pull command per
    wanted model) instead of running ``ollama pull`` with the app down.
    """
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")}, ollama_up=False)
    result = _run_machine(stack)
    models = _step(result.outcome.steps, "models")
    assert models.state == "FAIL"
    assert "cannot check the models" in models.detail
    assert stack.pulled == []
    assert "Start Ollama." in models.extra
    assert "Then run: corpus-kb models pull m-emb" in models.extra
    assert "Then run: corpus-kb models pull m-judge" in models.extra


def test_missing_models_pulled_with_flag() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")}, present={"m-emb", "rr:model"})
    result = _run_machine(stack)
    models = _step(result.outcome.steps, "models")
    assert models.state == "FIX"
    assert sorted(stack.pulled) == ["m-ctx", "m-judge", "m-sq"]
    assert any("llama-server" in line for line in models.extra)
    assert result.outcome.exit_code == 0


def test_missing_models_print_commands_without_flag() -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")}, present={"m-emb", "rr:model"})
    result = _run_machine(stack, pull_models=False)
    models = _step(result.outcome.steps, "models")
    assert models.state == "FIX"
    assert stack.pulled == []
    assert "ollama pull m-judge" in models.extra
    assert "ollama pull m-sq" in models.extra


def test_pull_failure_reports_fail_and_serves() -> None:
    """Pull failure: honest FAIL lines, but the run still serves."""
    stack = FakeStack(
        probes={DSN_5433: PgProbe(True, "up")}, present={"m-emb", "rr:model"}, pull_rc=1
    )
    result = _run_machine(stack)
    models = _step(result.outcome.steps, "models")
    assert models.state == "FAIL"
    assert "ollama pull m-judge" in models.extra
    assert result.outcome.exit_code == 0


def test_models_fail_never_gates_the_exit() -> None:
    """The exit table: only a database-stage FAIL exits 1.

    A models FAIL prints the fix lines and exits 0; the states stay
    honest in the report and the JSON sink.
    """
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")}, ollama_up=False)
    result = _run_machine(stack)
    assert result.outcome.exit_code == 0
    assert _step(result.outcome.steps, "models").state == "FAIL"
    assert _step(result.outcome.steps, "postgres").state == "OK"
    assert _step(result.outcome.steps, "schema").state == "OK"
    assert _step(result.outcome.steps, "doctor").state == "OK"


def test_runtime_dsn_missing_raises() -> None:
    with pytest.raises(ValueError):
        runtime_dsn({})


def test_model_present_tag_rules() -> None:
    present = {"nomic-embed-text:latest", "qwen3:4b"}
    assert model_present(present, "nomic-embed-text")
    assert model_present(present, "qwen3:4b")
    assert not model_present(present, "qwen3:8b")


# ---------------------------------------------------------------------------
# The config write-back
# ---------------------------------------------------------------------------


def test_write_connection_string_replaces_one_line(tmp_path: Path) -> None:
    from corpus_kb._setup.config_writeback import write_connection_string

    target = tmp_path / "config.yaml"
    target.write_text(
        "# header comment\ndatabase:\n"
        "  # the local runtime contract\n"
        "  connection_string: postgresql://old@localhost:5433/corpus_kb\n"
        "server:\n  port: 8010\n",
        encoding="utf-8",
    )
    notice = write_connection_string(target, DSN_5432)
    text = target.read_text(encoding="utf-8")
    assert DSN_5432 in text
    assert "postgresql://old@" not in text
    assert "# header comment" in text
    assert "# the local runtime contract" in text
    assert "port: 8010" in text
    assert "Wrote" in notice


def test_write_connection_string_appends_block(tmp_path: Path) -> None:
    import yaml

    from corpus_kb._setup.config_writeback import write_connection_string

    target = tmp_path / "config.yaml"
    target.write_text("server:\n  port: 8010\n", encoding="utf-8")
    write_connection_string(target, DSN_5432)
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert data["database"]["connection_string"] == DSN_5432
    assert data["server"]["port"] == 8010


def test_write_connection_string_creates_missing_file(tmp_path: Path) -> None:
    import yaml

    from corpus_kb._setup.config_writeback import write_connection_string

    target = tmp_path / "config.yaml"
    write_connection_string(target, DSN_5432)
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert data["database"]["connection_string"] == DSN_5432


def test_write_connection_string_rejects_ambiguous(tmp_path: Path) -> None:
    from corpus_kb._setup.config_writeback import write_connection_string

    target = tmp_path / "config.yaml"
    target.write_text(
        "database:\n  connection_string: a\nserver:\n  port: 1\ndatabase:\n"
        "  connection_string: b\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="connection_string"):
        write_connection_string(target, DSN_5432)


def test_config_write_target_env_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from corpus_kb._setup.config_writeback import config_write_target

    monkeypatch.setenv("CORPUS_KB_CONFIG", str(tmp_path / "pinned.yaml"))
    assert config_write_target() == tmp_path / "pinned.yaml"
    monkeypatch.delenv("CORPUS_KB_CONFIG")
    assert config_write_target() == Path("config.yaml")


# ---------------------------------------------------------------------------
# The CLI front door (fakes injected through build_deps)
# ---------------------------------------------------------------------------


def _write_cli_config(tmp_path: Path, dsn: str) -> Path:
    target = tmp_path / "config.yaml"
    target.write_text(f"database:\n  connection_string: {dsn}\n", encoding="utf-8")
    return target


def _use(monkeypatch: pytest.MonkeyPatch, stack: FakeStack) -> None:
    """Swap build_deps for fakes, but keep the REAL config write-back."""
    import corpus_kb.cli.cli_quickstart as cli_qs
    from corpus_kb._setup.config_writeback import config_write_target, write_connection_string

    def factory(config: dict[str, object], backend: str = "postgres") -> QuickstartDeps:
        deps = stack.deps(config)

        def write(dsn: str) -> str:
            stack.written.append(dsn)
            return write_connection_string(config_write_target(), dsn)

        deps.write_dsn = write
        return deps

    monkeypatch.setattr(cli_qs, "build_deps", factory)


def _cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dsn: str) -> None:
    monkeypatch.setenv("CORPUS_KB_CONFIG", str(_write_cli_config(tmp_path, dsn)))
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)


def test_cli_json_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(True, "up")})
    _use(monkeypatch, stack)
    _cli_env(tmp_path, monkeypatch, DSN_5433)
    result = runner.invoke(app, ["quickstart", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "ok"
    assert payload["exit_code"] == 0
    assert payload["adopted_dsn"] == DSN_5433
    assert any(step["name"] == "schema" for step in payload["steps"])


def test_cli_writes_adopted_dsn_to_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(False, "refused"), DSN_5432: PgProbe(True, "up")})
    _use(monkeypatch, stack)
    _cli_env(tmp_path, monkeypatch, DSN_5433)
    result = runner.invoke(app, ["quickstart"])
    assert result.exit_code == 0, result.output
    text = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert DSN_5432 in text
    assert "corpus-kb demo-kb" in result.output


def test_cli_no_write_does_not_touch_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(False, "refused"), DSN_5432: PgProbe(True, "up")})
    _use(monkeypatch, stack)
    _cli_env(tmp_path, monkeypatch, DSN_5433)
    result = runner.invoke(app, ["quickstart", "--no-write"])
    assert result.exit_code == 0, result.output
    text = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert DSN_5432 not in text
    assert DSN_5433 in text


def test_cli_exit_1_when_no_postgres(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stack = FakeStack(probes={DSN_5433: PgProbe(False, "refused")}, docker=False)
    _use(monkeypatch, stack)
    _cli_env(tmp_path, monkeypatch, DSN_5433)
    result = runner.invoke(app, ["quickstart", "--json"])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "failed"
    assert payload["adopted_dsn"] is None


def test_cli_provision_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stack = FakeStack(
        probes={
            DSN_5433: PgProbe(False, 'database "corpus_kb" does not exist', database_missing=True)
        }
    )
    _use(monkeypatch, stack)
    _cli_env(tmp_path, monkeypatch, DSN_5433)
    result = runner.invoke(
        app, ["quickstart", "--json", "--superuser-dsn", SUPER_DSN, "--no-write"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["adopted_dsn"] == DSN_5433
    assert stack.provisioned == [(SUPER_DSN, "corpus_kb")]


def test_cli_config_error_exit_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "retrieval:\n  matryoshka_enabled: true\nembedding:\n  mrl_trained: false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CORPUS_KB_CONFIG", str(bad))
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    result = runner.invoke(app, ["quickstart", "--json"])
    assert result.exit_code == 3, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "config_error"
    assert payload["exit_code"] == 3


def test_cli_quickstart_registered_in_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "quickstart" in result.output


def test_real_build_deps_wires_shared_modules() -> None:
    """The real factory wires the shared db_provision/schema_apply paths."""
    from corpus_kb._setup.db_provision import ensure_extensions, ensure_role_and_database
    from corpus_kb.cli.cli_quickstart import build_deps

    deps = build_deps(dict(CONFIG))
    assert deps.provision is ensure_role_and_database
    assert deps.ensure_extensions is ensure_extensions
    assert callable(deps.apply_schema)
    assert callable(deps.pg_probe)


# ---------------------------------------------------------------------------
# Backend choice (perf program W1-a item 5)
# ---------------------------------------------------------------------------


def _refuse_prompt() -> str:
    raise AssertionError("the prompt must not fire for an explicit backend")


def _pin_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str) -> None:
    """Point config_file_path at a tmp file with the given raw YAML."""
    from corpus_kb import config as config_module

    target = tmp_path / "config.yaml"
    target.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config_module, "config_file_path", lambda: target)


def _clear_backend_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear backend/config env vars and ensure teardown cleans them even if set during a test."""
    for key in (
        "CORPUS_KB_CONFIG",
        "CORPUS_KB_CONFIG_OVERLAY",
        "CORPUS_KB_DATABASE_URL",
        "CORPUS_KB_DATABASE_BACKEND",
    ):
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key, raising=False)


def test_choose_backend_explicit_duckdb_skips_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    _pin_user_config(monkeypatch, tmp_path, "database:\n  backend: duckdb\n")
    config = {"database": {"backend": "duckdb"}}
    assert choose_backend(config, _refuse_prompt) == "duckdb"


def test_choose_backend_explicit_postgres_with_dsn_skips_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    _pin_user_config(monkeypatch, tmp_path, "database:\n  connection_string: " + DSN_5432 + "\n")
    config = {"database": {"connection_string": DSN_5432}}
    assert choose_backend(config, _refuse_prompt) == "postgres"


def test_choose_backend_nothing_written_prompts_duckdb_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No user file (only the packaged defaults) means: ask once."""
    from corpus_kb import config as config_module
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    monkeypatch.setattr(config_module, "config_file_path", lambda: None)
    from corpus_kb.config import get_default_config

    config = dict(get_default_config())
    assert choose_backend(config, lambda: "") == "duckdb"


def test_choose_backend_prompt_decline_routes_postgres(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    _pin_user_config(monkeypatch, tmp_path, "server:\n  port: 8010\n")
    config: dict[str, object] = {}
    assert choose_backend(config, lambda: "postgres") == "postgres"  # a declined confirm


def test_choose_backend_env_override_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    monkeypatch.setenv("CORPUS_KB_DATABASE_BACKEND", "duckdb")
    _pin_user_config(monkeypatch, tmp_path, "database:\n  connection_string: " + DSN_5432 + "\n")
    config = {"database": {"backend": "postgres", "connection_string": DSN_5432}}
    assert choose_backend(config, _refuse_prompt) == "duckdb"


@pytest.mark.parametrize(
    ("dsn_value", "expected"),
    [
        ("duckdb:///local.duckdb", "duckdb"),
        ("local.duckdb", "duckdb"),
        ("/tmp/study.duckdb", "duckdb"),
        ("postgres://u:p@localhost:5432/kb", "postgres"),
        (DSN_5432, "postgres"),
    ],
)
def test_choose_backend_dsn_flag_routes_before_config_and_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dsn_value: str, expected: str
) -> None:
    """An explicit --dsn routes by scheme before config-file or prompt fallback."""
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    opposite = "postgres" if expected == "duckdb" else "duckdb"
    _pin_user_config(monkeypatch, tmp_path, f"database:\n  backend: {opposite}\n")
    config = {"database": {"backend": opposite}}
    assert choose_backend(config, _refuse_prompt, dsn=dsn_value) == expected


@pytest.mark.parametrize(
    ("env_url", "expected"),
    [
        ("duckdb:///env.duckdb", "duckdb"),
        ("env.duckdb", "duckdb"),
        ("postgres://u:p@localhost:5432/kb", "postgres"),
        (DSN_5432, "postgres"),
    ],
)
def test_choose_backend_database_url_env_routes_before_config_and_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env_url: str, expected: str
) -> None:
    """CORPUS_KB_DATABASE_URL routes by scheme before config-file or prompt fallback."""
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", env_url)
    opposite = "postgres" if expected == "duckdb" else "duckdb"
    _pin_user_config(monkeypatch, tmp_path, f"database:\n  backend: {opposite}\n")
    config = {"database": {"backend": opposite}}
    assert choose_backend(config, _refuse_prompt) == expected


def test_cli_dsn_and_env_url_route_without_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI --dsn and CORPUS_KB_DATABASE_URL route to Postgres in a scratch cwd without prompting."""
    import corpus_kb.cli.cli_quickstart as cli_qs

    _clear_backend_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_qs, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli_qs.typer, "confirm", lambda *_a, **_kw: _refuse_prompt())

    stack = FakeStack(probes={DSN_5432: PgProbe(True, "up")})
    _use(monkeypatch, stack)
    result = runner.invoke(app, ["quickstart", "--dsn", DSN_5432, "--no-write", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["adopted_dsn"] == DSN_5432

    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", DSN_5432)
    result_env = runner.invoke(app, ["quickstart", "--no-write", "--json"])
    assert result_env.exit_code == 0, result_env.output
    payload_env = json.loads(result_env.output)
    assert payload_env["adopted_dsn"] == DSN_5432


# ---------------------------------------------------------------------------
# The DuckDB route (perf program W1-a item 5)
# ---------------------------------------------------------------------------


def _stub_duckdb_setup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    extra_rc: int = 0,
    analytics_rc: int = 0,
    sidecar_rc: int = 0,
    extensions_rc: int = 0,
    write_rc: int = 0,
    dsn: str = "duckdb:///kb.duckdb",
) -> None:
    """Record-free stubs for the shared setup_duckdb helpers."""
    import corpus_kb._setup.setup_duckdb as sd

    monkeypatch.setattr(sd, "resolve_duckdb_dsn", lambda config, dsn_arg: dsn)
    monkeypatch.setattr(sd, "ensure_duckdb_extra", lambda: extra_rc)

    async def _analytics(actual: str) -> int:
        return analytics_rc

    monkeypatch.setattr(sd, "provision_analytics", _analytics)
    monkeypatch.setattr(sd, "provision_sidecar", lambda actual: sidecar_rc)
    monkeypatch.setattr(sd, "preinstall_extensions", lambda: extensions_rc)
    monkeypatch.setattr(sd, "write_config_pair", lambda path, actual: write_rc)


def test_duckdb_branch_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """The route runs the shared helpers and adopts the DuckDB pair."""
    _stub_duckdb_setup(monkeypatch)
    stack = FakeStack()
    machine = QuickstartRunner(QuickstartOptions(backend="duckdb"), stack.deps(dict(CONFIG)))
    code = asyncio.run(machine.run())
    assert code == 0
    names = [step.name for step in machine.outcome.steps]
    assert names[:6] == [
        "preflight-ollama",
        "duckdb-package",
        "duckdb-file",
        "sidecar",
        "extensions",
        "write-back",
    ]
    assert machine.outcome.adopted_dsn == "duckdb:///kb.duckdb"
    assert _step(machine.outcome.steps, "write-back").state == "FIX"
    assert stack.doctor_calls[-1]["database"] == {
        "backend": "duckdb",
        "connection_string": "duckdb:///kb.duckdb",
    }
    assert stack.env_dsns == ["duckdb:///kb.duckdb"]


def test_duckdb_branch_failed_step_skips_writeback(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed provisioning step keeps the config untouched (the setup guard)."""
    _stub_duckdb_setup(monkeypatch, analytics_rc=1)
    stack = FakeStack()
    machine = QuickstartRunner(QuickstartOptions(backend="duckdb"), stack.deps(dict(CONFIG)))
    code = asyncio.run(machine.run())
    assert code == 1
    assert machine.outcome.adopted_dsn is None
    assert _step(machine.outcome.steps, "duckdb-file").state == "FAIL"
    assert _step(machine.outcome.steps, "write-back").state == "SKIP"


def test_duckdb_branch_no_write_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_duckdb_setup(monkeypatch)
    stack = FakeStack()
    machine = QuickstartRunner(
        QuickstartOptions(backend="duckdb", no_write=True), stack.deps(dict(CONFIG))
    )
    code = asyncio.run(machine.run())
    assert code == 0
    assert _step(machine.outcome.steps, "write-back").state == "SKIP"


def test_duckdb_branch_failed_extra_short_circuits_without_crashing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Failed ensure_duckdb_extra() short-circuits with SKIP and leaves no orphan sidecar."""
    import sys

    import corpus_kb._setup.setup_duckdb as sd

    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "duckdb", None)
    monkeypatch.setattr(sd, "ensure_duckdb_extra", lambda: 1)

    stack = FakeStack()
    machine = QuickstartRunner(QuickstartOptions(backend="duckdb"), stack.deps(dict(CONFIG)))
    code = asyncio.run(machine.run())
    assert code == 1
    assert machine.outcome.adopted_dsn is None
    assert _step(machine.outcome.steps, "duckdb-package").state == "FAIL"
    for name in ("duckdb-file", "sidecar", "extensions", "write-back"):
        assert _step(machine.outcome.steps, name).state == "SKIP"
    assert not (tmp_path / "corpus.duckdb").exists()
    assert not (tmp_path / "corpus.duckdb.events.db").exists()
    assert not (tmp_path / "config.yaml").exists()


def test_cli_ctrl_c_aborts_without_provisioning_duckdb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl-C at the backend confirm prompt aborts non-zero and creates no files."""
    import typer

    import corpus_kb.cli.cli_quickstart as cli_qs

    _clear_backend_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_qs, "_stdin_is_tty", lambda: True)

    def _abort(*_args: object, **_kwargs: object) -> bool:
        raise typer.Abort()

    monkeypatch.setattr(cli_qs.typer, "confirm", _abort)
    result = runner.invoke(app, ["quickstart", "--no-pull-models"])
    assert result.exit_code != 0
    assert not (tmp_path / "corpus.duckdb").exists()
    assert not (tmp_path / "corpus.duckdb.events.db").exists()
    assert not (tmp_path / "config.yaml").exists()


def test_cli_non_tty_and_json_skip_prompt_and_keep_json_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--json and non-TTY skip the prompt and suppress setup_duckdb stdout chatter."""
    import corpus_kb._setup.setup_duckdb as sd
    import corpus_kb.cli.cli_quickstart as cli_qs

    _clear_backend_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_qs, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli_qs.typer, "confirm", lambda *_a, **_kw: _refuse_prompt())

    # Let setup_duckdb print real chatter; --json must keep stdout strictly JSON.
    monkeypatch.setattr(sd, "preinstall_extensions", lambda: (print("noisy ext line"), 0)[1])

    async def _fake_ollama(_url: str, path: str) -> tuple[int, dict[str, object]]:
        if path == "/api/version":
            return 200, {"version": "0.6.9"}
        return 200, {"models": []}

    async def _fake_doctor(_config: dict[str, object]) -> int:
        print("noisy doctor line")
        return 0

    monkeypatch.setattr(cli_qs, "_ollama_get", _fake_ollama)
    monkeypatch.setattr(cli_qs, "_run_doctor", _fake_doctor)

    result = runner.invoke(app, ["quickstart", "--no-pull-models", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "ok"
    assert payload["exit_code"] == 0
    assert payload["adopted_dsn"] and payload["adopted_dsn"].startswith("duckdb:///")
    assert "noisy ext line" not in result.output
    assert "noisy doctor line" not in result.output

    # Non-TTY without --json also skips the confirm prompt and defaults to duckdb.
    monkeypatch.setattr(cli_qs, "_stdin_is_tty", lambda: False)
    assert cli_qs._prompt_backend(json_output=False) == "duckdb"


def test_build_deps_duckdb_guards_postgres_stubs() -> None:
    """build_deps(config, 'duckdb') wires DuckDB-safe collaborators and guard stubs."""
    from corpus_kb.cli.cli_quickstart import build_deps

    deps = build_deps(dict(CONFIG), "duckdb")
    assert deps.docker_available() is False
    assert callable(deps.ollama_get)
    assert callable(deps.pull_model)
    assert callable(deps.run_doctor)
    assert callable(deps.set_env_dsn)
    assert deps.ensure_extensions is None
    with pytest.raises(RuntimeError, match="duckdb"):
        asyncio.run(deps.pg_probe(DSN_5432))
    with pytest.raises(RuntimeError, match="duckdb"):
        asyncio.run(deps.provision(SUPER_DSN, DsnParts("u", "p", "localhost", 5432, "kb")))
    with pytest.raises(RuntimeError, match="duckdb"):
        asyncio.run(deps.apply_schema(DSN_5432))
    with pytest.raises(RuntimeError, match="duckdb"):
        deps.write_dsn(DSN_5432)


def test_cli_quickstart_scratch_cwd_provisions_duckdb_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scratch-cwd CLI e2e: prompt -> real DuckDB migrations + sidecar + config.yaml."""
    import sqlite3

    import duckdb
    import yaml

    import corpus_kb._setup.setup_duckdb as sd
    import corpus_kb.cli.cli_quickstart as cli_qs

    _clear_backend_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_qs, "_stdin_is_tty", lambda: True)
    confirmed: list[str] = []

    def _accept(prompt: str, *, default: bool = False) -> bool:
        confirmed.append(prompt)
        return default

    async def _fake_ollama(_url: str, path: str) -> tuple[int, dict[str, object]]:
        if path == "/api/version":
            return 200, {"version": "0.6.9"}
        return 200, {"models": []}

    doctor_seen: list[dict[str, object]] = []

    async def _fake_doctor(config: dict[str, object]) -> int:
        doctor_seen.append(config)
        return 0

    monkeypatch.setattr(cli_qs.typer, "confirm", _accept)
    monkeypatch.setattr(cli_qs, "_ollama_get", _fake_ollama)
    monkeypatch.setattr(cli_qs, "_run_doctor", _fake_doctor)
    monkeypatch.setattr(sd, "preinstall_extensions", lambda: 0)

    result = runner.invoke(app, ["quickstart", "--no-pull-models"])
    assert result.exit_code == 0, result.output
    assert len(confirmed) == 1
    db_file = tmp_path / "corpus.duckdb"
    sidecar_file = tmp_path / "corpus.duckdb.events.db"
    cfg_file = tmp_path / "config.yaml"
    assert db_file.exists()
    assert sidecar_file.exists()
    assert cfg_file.exists()

    con = duckdb.connect(str(db_file), read_only=True)
    applied = con.execute("SELECT count(*) FROM schema_migrations").fetchone()
    con.close()
    assert applied is not None and applied[0] > 0

    with sqlite3.connect(str(sidecar_file)) as side:
        tables = {r[0] for r in side.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "stored_events" in tables

    cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert cfg["database"]["backend"] == "duckdb"
    assert cfg["database"]["connection_string"].startswith("duckdb:///")
    assert doctor_seen and doctor_seen[-1]["database"] == cfg["database"]


def test_duckdb_provisioning_pipeline_without_asyncpg(tmp_path: Path) -> None:
    """The DuckDB provisioning pipeline runs with asyncpg unimportable.

    A subprocess sets a blocked ``asyncpg`` sentinel (any module-level
    import raises) and drives the REAL shared pipeline: the migrate
    runner (explicit dims), the sidecar, and the config pair. The
    merged-config read stays out: ``get_default_config`` pulls the
    typed-defaults modules (research/cycle_consensus and friends) that
    still carry module-level asyncpg imports — that sweep is W1-b
    item 2, and its bare-install boot test upgrades this probe to the
    full route then. The subprocess keeps the pytest process free of
    import surgery (order-proof).
    """
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parent.parent
    script = tmp_path / "_route_probe.py"
    body = [
        "import sys",
        "from pathlib import Path",
        "",
        "sys.path.insert(0, sys.argv[1])",
        'sys.modules["asyncpg"] = None  # any module-level import now raises',
        "",
        "import corpus_kb._setup.quickstart",
        "import corpus_kb._setup.quickstart_types",
        "import corpus_kb._setup.quickstart_duckdb",
        "import corpus_kb._setup.setup_duckdb",
        "import corpus_kb._setup.migrate",
        "import corpus_kb.storage.gateway",
        "import corpus_kb.domain.events_tables",
        "",
        "from corpus_kb._setup.migrate import run_duckdb_migrations",
        "from corpus_kb._setup.setup_duckdb import provision_sidecar",
        "from corpus_kb._setup.config_writeback import write_database_pair",
        "",
        'dsn = "duckdb:///" + str(Path("corpus.duckdb").resolve()).replace("\\\\", "/")',
        "report = run_duckdb_migrations(dsn, embedding_dims=2560)",
        "assert report.applied or report.dry_run is False",
        "assert provision_sidecar(dsn) == 0, 'sidecar failed'",
        'write_database_pair(Path("config.yaml"), "duckdb", dsn)',
        'assert Path("corpus.duckdb").exists(), "no analytics file"',
        'assert Path("corpus.duckdb.events.db").exists(), "no sidecar"',
        'assert "backend: duckdb" in Path("config.yaml").read_text(encoding="utf-8")',
        'print("ROUTE-OK")',
    ]
    script.write_text(chr(10).join(body), encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("CORPUS_KB_")}
    result = subprocess.run(
        [sys.executable, str(script), str(root / "src")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, (
        "probe failed rc="
        + str(result.returncode)
        + "\nstdout="
        + result.stdout
        + "\nstderr="
        + result.stderr
    )
    assert "ROUTE-OK" in result.stdout


def test_choose_backend_unrecognized_dsn_prints_notice_and_prompts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unrecognized --dsn scheme prints one honest notice before prompting."""
    from corpus_kb import config as config_module
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    monkeypatch.setattr(config_module, "config_file_path", lambda: None)
    prompted: list[bool] = []

    def _ask() -> str:
        prompted.append(True)
        return "postgres"

    chosen = choose_backend({}, _ask, dsn="mysql://localhost:3306/kb")
    assert chosen == "postgres"
    assert prompted == [True]
    out = capsys.readouterr().out
    assert "Cannot detect storage backend from --dsn." in out


def test_choose_backend_unrecognized_dsn_env_backend_prints_notice_without_prompt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Env-resolved backend: the notice still prints and no prompt ever fires.

    The notice claims only what is always true — backend detection fell
    through — without claiming prompting or that the caller ignores the DSN.
    """
    from corpus_kb._setup.quickstart_types import choose_backend

    _clear_backend_env(monkeypatch)
    monkeypatch.setenv("CORPUS_KB_DATABASE_BACKEND", "duckdb")
    chosen = choose_backend({}, _refuse_prompt, dsn="mysql://localhost:3306/kb")
    assert chosen == "duckdb"
    assert "Cannot detect storage backend from --dsn." in capsys.readouterr().out


def test_duckdb_branch_relies_on_single_cli_json_sink(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Only the CLI --json sink captures stdout; run_duckdb_branch adds no second sink."""
    import corpus_kb._setup.setup_duckdb as sd
    import corpus_kb.cli.cli_quickstart as cli_qs

    _stub_duckdb_setup(monkeypatch)
    monkeypatch.setattr(sd, "preinstall_extensions", lambda: (print("branch-chatter"), 0)[1])
    stack = FakeStack()
    machine = QuickstartRunner(
        QuickstartOptions(backend="duckdb", json_output=True), stack.deps(dict(CONFIG))
    )
    assert asyncio.run(machine.run()) == 0
    # No branch-level stdout sink: direct runner output reaches stdout.
    assert "branch-chatter" in capsys.readouterr().out

    # Through the CLI with --json, the ONE CLI sink keeps stdout pure JSON,
    # even when --dsn carries an unrecognized scheme notice and steps print.
    _clear_backend_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_qs, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli_qs.typer, "confirm", lambda *_a, **_kw: _refuse_prompt())

    async def _fake_ollama(_url: str, path: str) -> tuple[int, dict[str, object]]:
        if path == "/api/version":
            return 200, {"version": "0.6.9"}
        return 200, {"models": []}

    async def _fake_doctor(_config: dict[str, object]) -> int:
        print("doctor-chatter")
        return 0

    monkeypatch.setattr(cli_qs, "_ollama_get", _fake_ollama)
    monkeypatch.setattr(cli_qs, "_run_doctor", _fake_doctor)

    result = runner.invoke(
        app, ["quickstart", "--dsn", "mysql://localhost/kb", "--no-pull-models", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["status"] == "ok"
    assert "branch-chatter" not in result.output
    assert "doctor-chatter" not in result.output
    assert "Cannot detect storage backend" not in result.output
