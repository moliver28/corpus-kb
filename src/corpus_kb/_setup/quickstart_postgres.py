"""The quickstart Postgres route: DSN resolution, schema, write-back.

The original six-step path (perf program W1-a split the storage routes
out of the runner): probe the configured DSN, resolve a reachable one
(configured, then ``--dsn``, then the localhost:5432 twin, then
provisioning via ``--superuser-dsn``), apply the schema, and persist
the adopted DSN into the local config.yaml. The Postgres-only imports
(``db_provision``) load at call time, so the DuckDB route never pulls
them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb._setup.quickstart_types import (
    DOCKER_HINTS,
    NO_DOCKER_HINTS,
    STATE_FAIL,
    STATE_FIX,
    STATE_OK,
    STATE_SKIP,
    RouteRunner,
)
from corpus_kb.storage.connect import redact_dsn

if TYPE_CHECKING:
    from corpus_kb._setup.quickstart_types import DsnParts


async def run_postgres_branch(runner: RouteRunner) -> None:
    """Run the Postgres steps and record each outcome."""
    await runner._preflight_ollama()
    probe = await runner._deps.pg_probe(runner._configured)
    state = STATE_OK if probe.ok else STATE_FAIL
    label = "reachable" if probe.ok else f"unreachable: {probe.detail}"
    runner._add("preflight-postgres", state, f"Configured DSN {label}", gates_exit=False)
    if runner._opts.dsn is not None:
        await _resolve(runner, runner._opts.dsn, "--dsn")
    else:
        await _resolve(runner, runner._configured, "configured DSN")
    if runner._adopted is not None and await _pre_grant(runner):
        await _apply_schema(runner)
        await _write_back(runner)


async def _resolve(runner: RouteRunner, dsn: str, label: str) -> None:
    from corpus_kb._setup.db_provision import fallback_dsn, parse_dsn

    probe = await runner._deps.pg_probe(dsn)
    if probe.ok:
        _adopt(runner, dsn, f"{label} reachable")
        return
    parts = parse_dsn(dsn)
    provisionable = probe.database_missing or probe.auth_failed
    if provisionable and runner._superuser_dsn is not None:
        await _provision_and_adopt(runner, dsn, parts, runner._superuser_dsn)
        return
    twin = fallback_dsn(parts)
    if not provisionable and twin != dsn and (await runner._deps.pg_probe(twin)).ok:
        _adopt(
            runner,
            twin,
            f"{label} unreachable ({probe.detail}); adopted the localhost:5432 twin",
        )
        return
    runner._add(
        "postgres",
        STATE_FAIL,
        f"No reachable Postgres ({probe.detail}).",
        _hints(runner),
    )


def _adopt(runner: RouteRunner, dsn: str, detail: str) -> None:
    runner._adopted = dsn
    runner.outcome.adopted_dsn = dsn
    runner._add("postgres", STATE_OK, f"{detail}; using {redact_dsn(dsn)}")


def _hints(runner: RouteRunner) -> tuple[str, ...]:
    if runner._deps.docker_available():
        return DOCKER_HINTS
    return NO_DOCKER_HINTS


async def _provision_and_adopt(
    runner: RouteRunner, dsn: str, parts: DsnParts, superuser: str
) -> None:
    report = await runner._deps.provision(superuser, parts)
    probe = await runner._deps.pg_probe(dsn)
    if not probe.ok:
        runner._add("provision", STATE_FAIL, f"{report}; still unreachable: {probe.detail}")
        return
    runner._add("provision", STATE_FIX, report)
    _adopt(runner, dsn, "reachable after provisioning")


async def _pre_grant(runner: RouteRunner) -> bool:
    """Pre-create the pgvector extension before the schema apply (#534 D3).

    ``storage/schema.sql`` line 15 runs ``CREATE EXTENSION`` as the app
    role, and pgvector is not trusted upstream, so a non-superuser role
    fails there. With a superuser DSN, the extension is created through
    it first (a failure stops the run before the noisy schema error).
    Without one, the step is an honest SKIP and the schema apply owns
    the statement (it succeeds wherever the extension already exists or
    is trusted).
    """
    if runner._superuser_dsn is None or runner._deps.ensure_extensions is None:
        runner._add(
            "vector-extension",
            STATE_SKIP,
            "--superuser-dsn absent: the schema apply owns CREATE EXTENSION",
            gates_exit=False,
        )
        return True
    from corpus_kb._setup.db_provision import parse_dsn

    try:
        report = await runner._deps.ensure_extensions(
            runner._superuser_dsn, parse_dsn(runner._adopted or "")
        )
    except Exception as exc:
        runner._add(
            "vector-extension",
            STATE_FAIL,
            f"Cannot pre-create the vector extension: {exc}",
            (
                "The schema apply needs it; give the app role superuser rights,",
                "or install pgvector so a trusted grant works.",
            ),
        )
        return False
    runner._add("vector-extension", STATE_FIX, report)
    return True


async def _apply_schema(runner: RouteRunner) -> None:
    try:
        result = await runner._deps.apply_schema(runner._adopted or "")
    except Exception as exc:
        runner._add("schema", STATE_FAIL, f"Schema application failed: {exc}")
        return
    extra = tuple(
        f"WARN: skipped {name} (needs the AGE/pgml server extensions)" for name in result.skipped
    )
    runner._add(
        "schema",
        STATE_OK,
        f"{len(result.applied)} migrations applied, {len(result.skipped)} skipped",
        extra,
    )


async def _write_back(runner: RouteRunner) -> None:
    if runner._opts.no_write:
        runner._add("write-back", STATE_SKIP, "--no-write: config.yaml not modified")
        return
    if runner._configured == runner._adopted:
        runner._add("write-back", STATE_SKIP, "The config already holds the adopted DSN")
        return
    notice = runner._deps.write_dsn(runner._adopted or "")
    runner._add("write-back", STATE_FIX, notice)
