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
