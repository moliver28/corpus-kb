"""The SQL route cannot read local files or server internals (RED-A-01).

DuckDB external access is turned off on the route connection, and the
statement guard refuses file/table functions before any connection runs.
Postgres-side file helpers and system relations are refused by the same
guard, and the existing READ ONLY transaction stays the engine net.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest

from corpus_kb.domain.models import SQLQuery
from corpus_kb.errors import WriteRefusedError
from corpus_kb.handlers.query_crud_reads import sql_query
from corpus_kb.handlers.query_sql_guard import refuse_unsafe_sql
from tests.mock_pg import FakeSqlGateway

TENANT = UUID(int=1)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_text('/etc/hosts')",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_json_auto('/etc/passwd')",
        "SELECT * FROM parquet_scan('/tmp/x.parquet')",
        "SELECT * FROM glob('/etc/*')",
        "SELECT * FROM query('SELECT 1')",
        "SELECT * FROM \"read_text\"('/etc/hosts')",
        "SELECT * FROM read_text /* comment */ ('/etc/hosts')",
    ],
)
def test_duckdb_file_and_table_functions_are_refused(sql: str) -> None:
    with pytest.raises(WriteRefusedError):
        refuse_unsafe_sql(sql, backend="duckdb")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_read_binary_file('/etc/passwd')",
        "SELECT lo_import('/etc/passwd')",
        "SELECT * FROM pg_catalog.pg_authid",
        'SELECT * FROM "pg_catalog"."pg_authid"',
        "SELECT * FROM pg_authid",
        "SELECT * FROM information_schema.tables",
    ],
)
def test_postgres_file_helpers_and_system_relations_are_refused(sql: str) -> None:
    with pytest.raises(WriteRefusedError):
        refuse_unsafe_sql(sql, backend="postgres")


def test_ordinary_sql_and_quoted_data_still_pass() -> None:
    refuse_unsafe_sql("SELECT 1", backend="duckdb")
    refuse_unsafe_sql("SELECT 'read_text(/etc/hosts)' AS note FROM documents", backend="duckdb")
    refuse_unsafe_sql("SELECT count(*) FROM documents", backend="postgres")


async def test_duckdb_route_disables_external_access_and_refuses_read_text(
    tmp_path: Path,
) -> None:
    from corpus_kb.storage.duckdb_gateway import DuckDbGateway

    secret = tmp_path / "secret.txt"
    secret.write_text("TOKEN-SHOULD-NOT-LEAK", encoding="utf-8")
    db = tmp_path / "route.duckdb"
    gateway = await DuckDbGateway.connect(str(db))
    try:
        await gateway.execute("CREATE TABLE probe(id int)")
        await gateway.execute("INSERT INTO probe VALUES (1)")

        rows = await sql_query(gateway, SQLQuery(tenant_id=TENANT, sql="SELECT id FROM probe"))
        assert [row["id"] for row in rows] == [1]
        setting = await sql_query(
            gateway,
            SQLQuery(tenant_id=TENANT, sql="SELECT current_setting('enable_external_access') AS v"),
        )
        assert setting == [{"v": False}]

        with pytest.raises(WriteRefusedError):
            await sql_query(
                gateway,
                SQLQuery(tenant_id=TENANT, sql=f"SELECT * FROM read_text('{secret}')"),
            )
        with pytest.raises(Exception) as engine_refusal:
            await gateway.fetch(f"SELECT * FROM read_text('{secret}')")
        assert "TOKEN-SHOULD-NOT-LEAK" not in str(engine_refusal.value)
    finally:
        await gateway.close()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT * FROM pg_catalog.pg_authid",
        "SELECT lo_import('/etc/passwd')",
        "COPY documents TO '/tmp/out.csv'",
        "COPY documents FROM '/tmp/in.csv'",
    ],
)
async def test_postgres_arm_refuses_before_any_statement_runs(sql: str) -> None:
    gateway = FakeSqlGateway({"SELECT 1": [{"ok": 1}]})
    with pytest.raises(WriteRefusedError):
        await sql_query(gateway, SQLQuery(tenant_id=TENANT, sql=sql))
    assert gateway.calls == []
