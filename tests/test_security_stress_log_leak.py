"""Security stress: error and audit paths must not echo secrets.

Pins redaction for connection strings with passwords, malformed DSN
errors, the stdio MCP connect failure, the HTTP error envelope, CLI
setup output, and the POSTGRES_SUPERUSER_PASSWORD environment value.
Auth headers sent to the API never reach the error envelope or logs.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from starlette.testclient import TestClient

from corpus_kb.api._body import error_response
from corpus_kb.api.http import create_http_app
from corpus_kb.errors import DatabaseUnavailableError
from corpus_kb.storage.connect import open_store, redact_dsn, redact_text

SECRET = "sup3r-s3cret-pw"


@pytest.mark.asyncio
async def test_open_store_connect_error_redacts_the_password() -> None:
    with pytest.raises(DatabaseUnavailableError) as excinfo:
        await open_store(f"postgresql://user:{SECRET}@127.0.0.1:1/db")
    message = str(excinfo.value)
    assert SECRET not in message
    assert "user:***@127.0.0.1:1/db" in message


def test_redact_helpers_mask_url_credentials() -> None:
    dsn = f"postgresql://user:{SECRET}@host:5432/db?sslmode=require"
    assert SECRET not in redact_dsn(dsn)
    assert redact_dsn(dsn) == "postgresql://user:***@host:5432/db"
    assert SECRET not in redact_text(f"cannot open {dsn}")
    assert redact_dsn("duckdb:///tmp/kb.duckdb") == "duckdb:///tmp/kb.duckdb"
    assert redact_dsn(f"not-a-dsn-{SECRET}") == "<redacted DSN>"


@pytest.mark.asyncio
async def test_server_wiring_connect_error_redacts_dsn_and_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncpg = pytest.importorskip("asyncpg")
    from corpus_kb.server_wiring import initialize_postgres_pool

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError(f"connect failed for postgresql://user:{SECRET}@host/db")

    monkeypatch.setattr(asyncpg, "create_pool", refuse)
    with pytest.raises(DatabaseUnavailableError) as excinfo:
        await initialize_postgres_pool(f"postgresql://user:{SECRET}@host:5432/db")
    message = str(excinfo.value)
    assert SECRET not in message
    assert "user:***@host:5432/db" in message


@pytest.mark.asyncio
async def test_mcp_stdio_connect_error_redacts_dsn_and_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from corpus_kb import config as config_module
    from corpus_kb import socket_client
    from corpus_kb._setup import version_guard
    from corpus_kb.mcp_server import _serve_stdio
    from corpus_kb.storage import connect as connect_module

    dsn = f"postgresql://user:{SECRET}@host:5432/db"

    async def no_route(_cfg: dict[str, object]) -> None:
        return None

    async def version_ok(_conn_str: str, _backend: str) -> None:
        return None

    async def fail_open(_conn_str: str) -> Any:
        raise ConnectionError(f"refused {dsn}")

    monkeypatch.setattr(
        config_module,
        "load_config",
        lambda: {"database": {"backend": "postgres", "connection_string": dsn}},
    )
    monkeypatch.setattr(socket_client, "resolve_route", no_route)
    monkeypatch.setattr(version_guard, "assert_store_supported", version_ok)
    monkeypatch.setattr(connect_module, "open_pool_typed_store", fail_open)
    with pytest.raises(DatabaseUnavailableError) as excinfo:
        await _serve_stdio()
    message = str(excinfo.value)
    assert SECRET not in message
    assert "user:***@host:5432/db" in message


def test_parse_dsn_error_does_not_echo_superuser_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from corpus_kb._setup.db_provision import _dsn_for_database, parse_dsn

    monkeypatch.setenv("POSTGRES_SUPERUSER_PASSWORD", SECRET)
    bad = f"not-a-dsn://user:{SECRET}@host:5432/db"
    with pytest.raises(ValueError) as parse_exc:
        parse_dsn(bad)
    assert SECRET not in str(parse_exc.value)
    with pytest.raises(ValueError) as retarget_exc:
        _dsn_for_database(bad, "corpus_kb")
    assert SECRET not in str(retarget_exc.value)


def test_error_response_redacts_dsn_in_envelope_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="corpus_kb.api._body")
    exc = RuntimeError(f"connect failed for postgresql://user:{SECRET}@host:5432/db")
    response = error_response(exc)
    assert SECRET not in response.body.decode("utf-8")
    assert SECRET not in caplog.text
    assert "user:***@host:5432/db" in response.body.decode("utf-8")


def test_api_error_envelope_never_echoes_auth_header_or_env_secrets(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    dsn = f"postgresql://user:{SECRET}@host:5432/db"
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", dsn)
    monkeypatch.setenv("POSTGRES_SUPERUSER_PASSWORD", SECRET)
    caplog.set_level(logging.DEBUG)
    client = TestClient(create_http_app(), raise_server_exceptions=False)
    response = client.get(
        "/api/documents?limit=-1",
        headers={"Authorization": f"Bearer auth-{SECRET}", "X-Api-Key": f"key-{SECRET}"},
    )
    assert response.status_code == 400
    combined = response.text + caplog.text
    assert SECRET not in combined
    assert f"auth-{SECRET}" not in combined
    assert f"key-{SECRET}" not in combined


def test_setup_dry_run_redacts_connection_string_password(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from corpus_kb._setup.setup_plan import setup_print_dry_run_steps

    dsn = f"postgresql://user:{SECRET}@localhost:5433/corpus_kb"
    setup_print_dry_run_steps("docker compose", dsn, "mid")
    output = capsys.readouterr().out
    assert SECRET not in output
    assert "user:" not in output and "localhost" not in output
    assert "redacted-dsn#" in output
