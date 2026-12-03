"""The base install boots without the Postgres stack (perf program W1-b).

Three guards:
  1. no module-level ``import asyncpg`` / ``import psycopg`` under
     ``src/corpus_kb`` (AST walk; every import is function-level or
     under TYPE_CHECKING),
  2. the whole CLI package, server wiring, MCP server, and installer
     import in a subprocess with a blocked ``asyncpg`` sentinel,
  3. ``load_config()`` resolves under the same sentinel (the config
     typed-defaults chain stays free of the PG stack).

The subprocess form keeps the pytest process free of import surgery and
is order-proof. CI's extras-less jobs (validation-gate installs
``.[dev]`` only) run the same property live.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "corpus_kb"


def _module_level_pg_importers() -> list[str]:
    """Files under src/corpus_kb with a top-level asyncpg/psycopg import."""
    offenders: list[str] = []
    for p in sorted(SRC.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in tree.body:  # module level only
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(name.split(".")[0] in {"asyncpg", "psycopg"} for name in names):
                offenders.append(f"{p.relative_to(ROOT)}:{node.lineno}")
    return offenders


def test_no_module_level_pg_imports_under_src() -> None:
    offenders = _module_level_pg_importers()
    assert not offenders, (
        "module-level Postgres imports reappeared (the [postgres] extra "
        "must stay optional): " + "; ".join(offenders[:10])
    )


_PROBE_SCRIPT = "\n".join(
    [
        "import sys",
        "sys.path.insert(0, sys.argv[1])",
        'sys.modules["asyncpg"] = None  # any module-level import now raises',
        'sys.modules["psycopg"] = None',
        "",
        "import corpus_kb.cli  # noqa: F401  (the whole command surface)",
        "import corpus_kb.server_wiring  # noqa: F401",
        "import corpus_kb.mcp_server  # noqa: F401",
        "import corpus_kb._setup.install  # noqa: F401",
        "",
        "from corpus_kb.config import load_config",
        "",
        "load_config()",
        'print("BARE-INSTALL-OK")',
    ]
)


def test_base_install_boot_is_asyncpg_free(tmp_path: Path) -> None:
    script = tmp_path / "_bare_probe.py"
    script.write_text(_PROBE_SCRIPT, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(script), str(ROOT / "src")],
        cwd=tmp_path,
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
    assert "BARE-INSTALL-OK" in result.stdout


_RUNTIME_PROBE = "\n".join(
    [
        "import asyncio",
        "import os",
        "import sys",
        "import tempfile",
        "sys.path.insert(0, sys.argv[1])",
        'sys.modules["asyncpg"] = None',
        'sys.modules["psycopg"] = None',
        "import duckdb",
        "path = os.path.join(tempfile.mkdtemp(), 'probe.duckdb').replace(os.sep, '/')",
        "duckdb.connect(path).close()  # scratch store file",
        "dsn = 'duckdb:///' + path",
        "cfg = {'database': {'backend': 'duckdb', 'connection_string': dsn}}",
        "",
        "# 1. store version guard, DuckDB arm (fresh store answers None)",
        "from corpus_kb._setup.version_guard import assert_store_supported",
        "assert asyncio.run(assert_store_supported(dsn, 'duckdb')) is None",
        "",
        "# 2. graph store factory, DuckDB arm",
        "from corpus_kb.storage.graph_factory import create_graph_store",
        "store = asyncio.run(create_graph_store(cfg, None, 'duckdb'))",
        "asyncio.run(store.close())",
        "",
        "# 3. the CLI store bootstrap, DuckDB arm",
        "from corpus_kb.cli.cli_store import wired_store",
        "",
        "async def _wired():",
        "    async with wired_store(cfg=cfg) as wired:",
        "        assert wired.store is not None",
        "",
        "asyncio.run(_wired())",
        "",
        "# 4. events tables probe, DuckDB arm (missing sidecar answers False)",
        "from corpus_kb.domain.events_tables import events_tables_present",
        "assert asyncio.run(events_tables_present(dsn, 'duckdb')) is False",
        "",
        "# 5. RRF fusion, pure DuckDB arm",
        "from corpus_kb.research.retrieval import _rrf",
        "assert asyncio.run(_rrf(None, [], [], 0, 60, duck=True)) == []",
        "",
        "# 6. CLI error mapping without the drivers",
        "from corpus_kb.cli.cli_support import _cli_error_exit",
        "assert _cli_error_exit(ValueError('no such gate')) == 1",
        'print("RUNTIME-OK")',
    ]
)


def test_duckdb_runtime_paths_run_without_the_drivers(tmp_path: Path) -> None:
    """The DuckDB arms of the dual-backend operations run driver-free.

    The boot probe above proves module IMPORT; this probe CALLS the
    operations the review flagged (version guard, graph factory, CLI
    store bootstrap, events probe, RRF fusion, CLI error mapping) with
    both drivers blocked. Any asyncpg/psycopg import on these paths
    raises ImportError and fails the probe.
    """
    script = tmp_path / "_runtime_probe.py"
    script.write_text(_RUNTIME_PROBE, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(script), str(ROOT / "src")],
        cwd=tmp_path,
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
    assert "RUNTIME-OK" in result.stdout
