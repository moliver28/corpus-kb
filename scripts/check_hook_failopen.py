"""Fail if any plugin hook command can block tools when its script is missing.

Python exits with code 2 when it cannot open a script. Claude Code treats exit
code 2 as "block this tool call". A hook command that runs `python3 <path>`
without a file check therefore blocks every tool when the path is gone.
Required form: f="<path>"; [ -f "$f" ] || exit 0; exec python3 "$f"
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD = re.compile(r'\[ -f "\$f" \] \|\| exit 0')
RUNS_SCRIPT = re.compile(r'\b(python3?|bash|sh|node)\b')


def commands(data):
    for groups in data.get("hooks", {}).values():
        for group in groups:
            for hook in group.get("hooks", []):
                if hook.get("type") == "command":
                    yield hook.get("command", "")


def violations(root=ROOT):
    found = []
    for path in sorted(root.glob("plugins/*/hooks/hooks.json")):
        for cmd in commands(json.loads(path.read_text())):
            if RUNS_SCRIPT.search(cmd) and not GUARD.search(cmd):
                found.append((str(path.relative_to(root)), cmd))
    return found


if __name__ == "__main__":
    bad = violations()
    for path, cmd in bad:
        print(f"{path}: unguarded hook command: {cmd}")
    sys.exit(1 if bad else 0)
