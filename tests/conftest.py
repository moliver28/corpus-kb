"""Shared pytest configuration and fixtures."""

from __future__ import annotations

import functools
import os
import socket
import sys
import types
from pathlib import Path
from urllib.parse import urlparse

import pytest

# The F3b differential leg (tests/test_f3b_live_leg.py) reuses the
# flagship gate's stub world. Re-export the fixture HERE so that module
# sees it by bare name without importing a fixture as a value (ruff
# F401/F811 cannot see pytest's fixture resolution).
from test_surface_parity_deep import parity_env as parity_env

# Pin ``tests`` to this directory BEFORE any test module imports.
#
# The repo's tests/ has no __init__.py on purpose (pytest collects modules
# root-free so siblings import each other by bare module name). A stray
# top-level ``tests`` package inside a PyPI wheel (textstat ships one) then
# shadows this directory and breaks ``from tests.mock_pg import ...`` in the
# DB test modules. Registering the package explicitly wins that race.
_TESTS_DIR = Path(__file__).resolve().parent


@pytest.fixture()
def claude_sdk_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """The minimal claude_agent_sdk facade for sdk-less CI runs.

    The CI test legs sync the repo WITHOUT the ``[chat]`` extra, so the
    real ``claude_agent_sdk`` is absent there; the chat adapter tests
    exercise adapter logic, not the sdk runtime. When the real package
    imports, the fixture is a no-op; otherwise a faithful stub answers
    for ``tool``/``ToolAnnotations``, the typed CLI/process errors and
    the ``types`` submodule (issue #784 extras cut + 69892bed).
    """
    import importlib

    try:
        importlib.import_module("claude_agent_sdk")
        return
    except ImportError:
        pass
    sdk = types.ModuleType("claude_agent_sdk")

    class CLIConnectionError(Exception):
        pass

    class ProcessError(Exception):
        pass

    def tool(name: str, description: str, schema: dict, annotations: object = None):
        def deco(fn):
            # The real sdk returns an SdkMcpTool exposing .handler (the
            # agent-tool contract the tests reach for).
            return types.SimpleNamespace(
                name=name,
                description=description,
                inputSchema=schema,
                input_schema=schema,
                annotations=annotations,
                handler=fn,
            )

        return deco

    sdk.CLIConnectionError = CLIConnectionError
    sdk.CLINotFoundError = CLIConnectionError
    sdk.ProcessError = ProcessError
    sdk.tool = tool
    sdk.ToolAnnotations = lambda **kw: types.SimpleNamespace(**kw)
    sdk.create_sdk_mcp_server = lambda server_name, tools=None: types.SimpleNamespace(
        name=server_name, tools=tools
    )
    sdk.ClaudeAgentOptions = lambda **kw: types.SimpleNamespace(
        **{**kw, "_type": "ClaudeAgentOptions"}
    )
    sdk.PermissionResultAllow = lambda **kw: types.SimpleNamespace(
        **{**kw, "_type": "PermissionResultAllow", "behavior": "allow"}
    )
    sdk.PermissionResultDeny = lambda **kw: types.SimpleNamespace(
        **{**kw, "_type": "PermissionResultDeny", "behavior": "deny"}
    )
    sdk.HookMatcher = lambda **kw: types.SimpleNamespace(**kw)
    sdk.list_sessions = lambda *a, **k: []
    sdk.ClaudeSDKClient = lambda *a, **k: types.SimpleNamespace()
    types_mod = types.ModuleType("claude_agent_sdk.types")
    types_mod.PreToolUseHookInput = dict
    sdk.types = types_mod
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", sdk)
    monkeypatch.setitem(sys.modules, "claude_agent_sdk.types", types_mod)


def _pin_local_tests_package() -> None:
    existing = sys.modules.get("tests")
    existing_paths = [Path(p).resolve() for p in getattr(existing, "__path__", ())]
    if _TESTS_DIR in existing_paths:
        return
    package = types.ModuleType("tests")
    package.__path__ = [str(_TESTS_DIR)]
    sys.modules["tests"] = package


_pin_local_tests_package()


# Markers are registered in ONE place: [tool.pytest.ini_options].markers in
# pyproject.toml (issue 235). This hook only SKIPS on the capability checks.


def _postgres_dsn() -> str:
    return os.environ.get(
        "CORPUS_KB_DATABASE_URL",
        "postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb_test",
    )


@functools.lru_cache(maxsize=1)
def _postgres_reachable() -> bool:
    """TCP-probe the configured Postgres host:port (once per session)."""
    parsed = urlparse(_postgres_dsn())
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


@functools.lru_cache(maxsize=1)
def _postgres_superuser_reason() -> str | None:
    """None when the admin role can log in, else a skip reason that guides.

    The research-domain and migration tests create databases and extensions
    through the admin role (tests/research_db.py). The role defaults match
    the CI service image; a local server often uses different roles. This
    probe tries the admin DSN once per session and names the variables to
    set when it cannot connect (issue #358).
    """
    import asyncio

    import research_db

    async def _connect() -> None:
        import asyncpg

        conn = await asyncpg.connect(research_db.SUPER_DSN, timeout=5)
        await conn.close()

    try:
        asyncio.run(_connect())
    except Exception as exc:
        return (
            f"Postgres admin role unreachable ({type(exc).__name__}). "
            "Set POSTGRES_SUPERUSER, POSTGRES_SUPERUSER_PASSWORD, and "
            "CORPUS_KB_DATABASE_URL for your server. "
            "See docs/DEVELOPMENT.md, section 'Local test database'."
        )
    return None


def _ollama_base_url() -> str:
    """The configured Ollama base URL (``embedding.base_url``)."""
    from corpus_kb.config import load_config

    try:
        embedding = load_config().get("embedding")
    except Exception:
        return "http://localhost:11434"
    base = embedding.get("base_url") if isinstance(embedding, dict) else None
    return str(base) if base else "http://localhost:11434"


@functools.lru_cache(maxsize=1)
def _ollama_available() -> bool:
    """One cached ``/api/version`` probe against the configured Ollama.

    The ``requires_ollama`` marker (issue #340) skips live-model legs on a
    host where Ollama is down, instead of letting them fail on unreachable
    embeds. The probe is cached, so one HTTP hit serves the whole session.
    The probe rides the tests/live_services.py guard: a base that is not a
    loopback service answers "not available" (skip), never a remote hit.
    """
    from tests.live_services import loopback_probe_status

    status = loopback_probe_status(_ollama_base_url(), "/api/version", timeout=2.0)
    return status == 200


def _ollama_skip_reason() -> str:
    return f"Ollama is not reachable at {_ollama_base_url()}. This test is marked requires_ollama."


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Skip tests that require capabilities unavailable on the current host."""
    import importlib.util

    if "requires_hi_res" in item.keywords:
        if sys.platform == "win32":
            pytest.skip("hi_res requires detectron2, unavailable on native Windows")
        try:
            importlib.import_module("detectron2")
        except ImportError:
            pytest.skip("hi_res requires detectron2")
    if "requires_postgres" in item.keywords:
        if importlib.util.find_spec("asyncpg") is None:
            pytest.skip("asyncpg not installed (the [postgres] extra is absent)")
        if not _postgres_reachable():
            pytest.skip("Postgres not reachable")
        reason = _postgres_superuser_reason()
        if reason is not None:
            pytest.skip(reason)
    if "requires_ollama" in item.keywords and not _ollama_available():
        pytest.skip(_ollama_skip_reason())


@pytest.fixture
async def pg_pool():
    """Provide an asyncpg connection pool for tests.

    Skips tests if Postgres is not available, naming the condition: a
    reachable server whose target database does not exist is a
    provisioning condition (createdb or point CORPUS_KB_DATABASE_URL at a
    provisioned database), not a product fault.
    """
    import asyncpg

    dsn = os.environ.get(
        "CORPUS_KB_DATABASE_URL",
        "postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb_test",
    )
    try:
        pool = await asyncpg.create_pool(
            dsn,
            min_size=1,
            max_size=2,
            timeout=5,
        )
    except asyncpg.InvalidCatalogNameError as exc:
        pytest.skip(
            f"the database named by CORPUS_KB_DATABASE_URL does not exist ({dsn}): {exc}. "
            "Create it (createdb) or point CORPUS_KB_DATABASE_URL at a provisioned database."
        )
    except Exception:
        pytest.skip("Postgres not available")
    yield pool
    await pool.close()


@pytest.fixture
async def graph_store(pg_pool):
    """Provide a PostgresGraphStore for tests."""
    from corpus_kb.storage.graph_store import PostgresGraphStore

    store = PostgresGraphStore(pg_pool)
    yield store
    await store.close()


@pytest.fixture(autouse=True)
def _noop_graph_advance_on_parity_world(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stub the graph projection fold inside the surface-parity world.

    The parity legs answer ``add_entity``/``add_relation`` through the
    real tool layer, whose read-your-writes fold (issue #530) needs a
    live store. Every other advance in that offline world is stubbed the
    same way, so the tool envelope stays the one real thing per leg.
    """
    if "parity_env" not in request.fixturenames:
        return

    async def _noop(pool: object, tenant_id: object) -> None:
        return None

    monkeypatch.setattr("corpus_kb.projections.catchup.advance_graph_projections", _noop)


# ---------------------------------------------------------------------------
# Research-domain throwaway database (todo-11): requested-only session
# fixture — tests that never ask for it pay nothing; CI (no Postgres) skips
# via the requires_postgres marker before the fixture runs.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def research_dsn():
    import asyncio
    import os

    import research_db

    reason = _postgres_superuser_reason()
    if reason is not None:
        pytest.skip(reason)
    dsn = asyncio.run(research_db.create_research_db())
    saved = os.environ.get("CORPUS_KB_DATABASE_URL")
    saved_snapshot = os.environ.get("CORPUS_KB_SNAPSHOT_PERIOD")
    research_db.set_env(dsn)
    asyncio.run(research_db.reset_singletons())

    async def _bind_app() -> None:
        from corpus_kb.domain.application import get_app

        # Bind by explicit DSN: the app cache is keyed on (backend, DSN), so
        # a bare get_app() would resolve config.yaml (the compose stack) and
        # build a second app on the wrong database.
        get_app(dsn)

    asyncio.run(_bind_app())
    # Restore immediately: the eventsourcing singleton stays bound to the
    # throwaway DB, but pg_pool-based tests keep their original DSN.
    if saved is None:
        os.environ.pop("CORPUS_KB_DATABASE_URL", None)
    else:
        os.environ["CORPUS_KB_DATABASE_URL"] = saved
    if saved_snapshot is None:
        os.environ.pop("CORPUS_KB_SNAPSHOT_PERIOD", None)
    else:
        os.environ["CORPUS_KB_SNAPSHOT_PERIOD"] = saved_snapshot
    yield dsn
    asyncio.run(research_db.drop_research_db())


@pytest.fixture
async def fresh_research_app(research_dsn: str) -> str:
    """Rebind the research eventsourcing app for ONE test, on its own loop.

    The session ``research_dsn`` fixture binds the app once, on the
    throwaway event loop of an ``asyncio.run`` call. Handing that stale
    app (whose psycopg pool is pinned to a dead loop) to later tests ends
    in ``PoolTimeout: couldn't get a connection after 30.00 sec`` some
    distance into the session — observed on the CI leg and in long local
    sessions alike. Each research test instead resets the singletons,
    points the env at the throwaway database (no-arg ``get_app()`` calls
    resolve it), and builds a fresh app on the current loop. The env is
    restored on teardown so later pg_pool-based tests keep their own DSN.
    """
    import os

    import research_db

    saved_url = os.environ.get("CORPUS_KB_DATABASE_URL")
    saved_snapshot = os.environ.get("CORPUS_KB_SNAPSHOT_PERIOD")
    research_db.set_env(research_dsn)
    await research_db.reset_singletons()
    from corpus_kb.domain.application import get_app

    get_app(research_dsn)
    yield research_dsn
    # Close THIS test's app (its pool is pinned to this test's loop) before
    # the loop goes away, then restore the env exactly like the session
    # fixture does.
    await research_db.reset_singletons()
    if saved_url is None:
        os.environ.pop("CORPUS_KB_DATABASE_URL", None)
    else:
        os.environ["CORPUS_KB_DATABASE_URL"] = saved_url
    if saved_snapshot is None:
        os.environ.pop("CORPUS_KB_SNAPSHOT_PERIOD", None)
    else:
        os.environ["CORPUS_KB_SNAPSHOT_PERIOD"] = saved_snapshot


@pytest.fixture
async def research_pool(fresh_research_app: str):
    import asyncpg

    pool = await asyncpg.create_pool(fresh_research_app, min_size=1, max_size=4)
    yield pool
    await pool.close()


@pytest.fixture
async def superuser(research_dsn):
    import research_db

    conn = await research_db.superuser_conn()
    yield conn
    await conn.close()


@pytest.fixture
async def reader_and_app(fresh_research_app: str):
    from corpus_kb.domain.application import get_app
    from corpus_kb.projections.event_reader import EventReader

    dsn = fresh_research_app
    app = get_app(dsn)
    pool = await __import__("asyncpg").create_pool(dsn)
    try:
        yield EventReader(pool, app.mapper, app.recorder.events_table_name), app
    finally:
        await pool.close()


@pytest.fixture
async def pool(fresh_research_app: str):
    import asyncpg

    pool = await asyncpg.create_pool(fresh_research_app, min_size=1, max_size=4)
    yield pool
    await pool.close()


# ---------------------------------------------------------------------------
# DuckDB gateway fixtures (storage portability program, rules 21 and 23).
# The backend-parametrized fixture takes its file PATH as a fixture argument,
# never the env var (research_dsn mutates CORPUS_KB_DATABASE_URL). Teardown
# order is rule 21: close apps, then gateways, then delete files — Windows
# raises PermissionError when an open database file is removed, so fixtures
# always close().
# ---------------------------------------------------------------------------


@pytest.fixture
def duckdb_path(tmp_path: Path) -> Path:
    """A fresh DuckDB database file path for one test."""
    return tmp_path / "gateway.duckdb"


@pytest.fixture
async def duckdb_gateway(duckdb_path: Path):
    from corpus_kb.storage.gateway import DuckDbGateway

    gateway = await DuckDbGateway.connect(str(duckdb_path))
    try:
        yield gateway
    finally:
        await gateway.close()


#: Storage backends the suite can exercise today. The postgres leg joins when
#: the full-parity harness lands (the PG service is live on the ubuntu CI leg
#: since phase B); without Postgres the pg_pool fixture skips that leg.
STORAGE_BACKENDS = ("duckdb",)


@pytest.fixture(params=STORAGE_BACKENDS)
def backend(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
async def any_gateway(backend: str, request: pytest.FixtureRequest, duckdb_path: Path):
    """Backend-parametrized SqlGateway: a DuckDB file gateway or the PG pool."""
    from corpus_kb.storage.gateway import DuckDbGateway, PostgresGateway

    if backend == "duckdb":
        gateway = await DuckDbGateway.connect(str(duckdb_path))
        try:
            yield gateway
        finally:
            await gateway.close()
        return
    pool = await request.getfixturevalue("pg_pool")
    yield PostgresGateway(pool)
