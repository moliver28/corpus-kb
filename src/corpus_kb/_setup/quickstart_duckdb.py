"""The quickstart DuckDB route: the shared setup_duckdb pipeline.

``corpus-kb quickstart`` routes here when the resolved storage backend
is duckdb (perf program W1-a item 5). Every provisioning step REUSES
the ``setup --backend duckdb`` helpers — one pipeline, no duplicated
SQL. The setup module is imported at call time so the route stays free
of the Postgres-only import chain, and the write-back keeps the same
guard as setup: the config pair is written only when every prior step
succeeded.
"""

from __future__ import annotations

import contextlib
import io
from types import ModuleType

from corpus_kb._setup.config_writeback import config_write_target
from corpus_kb._setup.quickstart_types import (
    STATE_FAIL,
    STATE_FIX,
    STATE_OK,
    STATE_SKIP,
    RouteRunner,
)
from corpus_kb.storage.duckdb_support import events_sidecar_path


async def _run_provisioning_steps(runner: RouteRunner, duckdb_setup: ModuleType, dsn: str) -> bool:
    """Run the setup_duckdb provisioning steps; return True when any step failed."""
    add = runner._add
    if duckdb_setup.ensure_duckdb_extra():
        add("duckdb-package", STATE_FAIL, "The duckdb package did not install")
        reason = "Skipped; the duckdb package is missing"
        add("duckdb-file", STATE_SKIP, reason)
        add("sidecar", STATE_SKIP, reason)
        add("extensions", STATE_SKIP, reason)
        add("write-back", STATE_SKIP, "Setup failed; the config was not changed")
        return True
    add("duckdb-package", STATE_OK, "duckdb python package ready")

    failed = False
    if await duckdb_setup.provision_analytics(dsn):
        add("duckdb-file", STATE_FAIL, "The migrations did not apply; read the output above")
        failed = True
    else:
        add("duckdb-file", STATE_OK, f"Analytics file and migrations ready: {dsn}")

    if duckdb_setup.provision_sidecar(dsn):
        add("sidecar", STATE_FAIL, "The event store could not be created")
        failed = True
    else:
        add("sidecar", STATE_OK, f"Event store ready: {events_sidecar_path(dsn)}")

    if duckdb_setup.preinstall_extensions():
        add("extensions", STATE_FAIL, "The fts extension is missing; search stays degraded")
        failed = True
    else:
        add("extensions", STATE_OK, "fts ready (vss optional)")

    if failed:
        add("write-back", STATE_SKIP, "Setup failed; the config was not changed")
    elif runner._opts.no_write:
        add("write-back", STATE_SKIP, "--no-write: config.yaml not modified")
    elif duckdb_setup.write_config_pair(config_write_target(), dsn):
        add("write-back", STATE_FAIL, "The config pair did not write")
    else:
        add("write-back", STATE_FIX, f"Wrote {config_write_target()} (database.backend: duckdb)")
    return failed


async def run_duckdb_branch(runner: RouteRunner) -> None:
    """Run the DuckDB steps, record each outcome, and set the exit code."""
    import corpus_kb._setup.setup_duckdb as duckdb_setup

    add = runner._add
    config = runner._deps.config
    dsn = duckdb_setup.resolve_duckdb_dsn(config, runner._opts.dsn or "")

    await runner._preflight_ollama()

    try:
        events_sidecar_path(dsn)
    except Exception as exc:
        add("duckdb", STATE_FAIL, f"Cannot derive the sidecar path: {exc}")
        runner.outcome.exit_code = 1
        return

    sink = (
        contextlib.redirect_stdout(io.StringIO())
        if runner._opts.json_output
        else contextlib.nullcontext()
    )
    with sink:
        failed = await _run_provisioning_steps(runner, duckdb_setup, dsn)

    if not failed:
        runner._adopted = dsn
        runner._adopted_backend = "duckdb"
        runner.outcome.adopted_dsn = dsn
    await runner._step_models()
    await runner._step_doctor()
    gates = (step.state == STATE_FAIL and step.gates_exit for step in runner.outcome.steps)
    runner.outcome.exit_code = 1 if any(gates) else 0


__all__ = ["run_duckdb_branch"]
