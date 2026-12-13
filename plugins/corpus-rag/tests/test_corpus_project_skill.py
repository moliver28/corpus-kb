"""The corpus-project skill names real commands (issue #744 step 5).

The front matter parses as name plus description, and every corpus-rag
subcommand the skill names exists in cli_spec's parser. The parser is
walked with ast, not text search. Stdlib only, so the CI plugin job
runs it without extra tools.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

SKILL = PLUGIN / "skills" / "corpus-project" / "SKILL.md"


def _front_matter() -> dict[str, str]:
    text = SKILL.read_text(encoding="utf-8")
    fence = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert fence, "the skill is missing its front matter"
    out: dict[str, str] = {}
    for line in fence.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep:
            out[key.strip()] = value.strip()
    return out


def test_front_matter_names_the_skill() -> None:
    meta = _front_matter()
    assert meta["name"] == "corpus-project"
    assert len(meta["description"]) > 20


def test_skill_commands_exist_in_cli_spec() -> None:
    """Every corpus-rag subcommand the skill names is a real subparser."""
    tree = ast.parse((PLUGIN / "cli_spec.py").read_text(encoding="utf-8"))
    subs: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_parser"
        ):
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                subs.add(first.value)
    named = set(re.findall(r"corpus-rag ([a-z][a-z-]+)", SKILL.read_text(encoding="utf-8")))
    assert named, "the skill names no corpus-rag commands"
    assert named <= subs, f"unknown commands: {sorted(named - subs)}"