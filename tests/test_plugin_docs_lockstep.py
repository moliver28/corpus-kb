"""PLUGIN.md lockstep (PORT-04 step 7): docs match the patched plugin.

Two checks, no text-search assertions: every corpus-rag subcommand the
docs name exists in cli_spec.py (parser walked with ast), and the
userConfig keys in the docs table equal the plugin.json keys (read
with jq). Skips honestly when jq is not on PATH.
"""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "PLUGIN.md"
PLUGIN = ROOT / "plugins" / "corpus-rag"

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None, reason="jq is not on PATH"
)


def _cli_subcommands() -> set[str]:
    tree = ast.parse((PLUGIN / "cli_spec.py").read_text(encoding="utf-8"))
    subs: set[str] = {str(first.value) for node in ast.walk(tree)
                      if isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "add_parser"
                      for first in node.args[:1]
                      if isinstance(first, ast.Constant)}
    return subs


def _docs_commands() -> set[str]:
    text = DOC.read_text(encoding="utf-8")
    return set(re.findall(r"`corpus-rag ([a-z][a-z-]+)`", text))


def _plugin_config_keys() -> set[str]:
    manifest = PLUGIN / ".claude-plugin" / "plugin.json"
    out = subprocess.run(
        ["jq", "-r", ".userConfig | keys[]", str(manifest)],
        text=True,
        capture_output=True,
        check=True,
        timeout=60,
    )
    return {line.strip() for line in out.stdout.splitlines() if line.strip()}


def _docs_config_keys() -> set[str]:
    rows = set()
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if line.startswith("| `") and "userConfig" not in line:
            row = line.strip().strip("|")
            cells = [cell.strip() for cell in row.split("|")]
            if len(cells) >= 3:
                key = cells[0].strip("`")
                if re.fullmatch(r"[a-z_]+", key):
                    rows.add(key)
    return rows


def test_docs_commands_exist_in_cli_spec() -> None:
    unknown = _docs_commands() - _cli_subcommands()
    assert not unknown, f"docs name unknown corpus-rag commands: {sorted(unknown)}"


def test_docs_config_keys_equal_plugin_json() -> None:
    assert _docs_config_keys() == _plugin_config_keys()