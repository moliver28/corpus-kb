import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_hook_failopen as c  # noqa: E402


def write(root, cmd):
    p = root / "plugins" / "x" / "hooks" / "hooks.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": cmd}]}]}}))


def test_repo_hooks_are_all_guarded():
    assert c.violations() == []


def test_unguarded_command_is_flagged(tmp_path):
    write(tmp_path, 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/a.py"')
    assert len(c.violations(tmp_path)) == 1


def test_guarded_command_passes(tmp_path):
    write(tmp_path, 'f="${CLAUDE_PLUGIN_ROOT}/hooks/a.py"; [ -f "$f" ] || exit 0; exec python3 "$f"')
    assert c.violations(tmp_path) == []


def test_every_repo_hook_command_exits_zero_when_script_is_missing(tmp_path):
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(tmp_path / "gone")}
    for path in c.ROOT.glob("plugins/*/hooks/hooks.json"):
        for cmd in c.commands(json.loads(path.read_text())):
            r = subprocess.run(["sh", "-c", cmd], input="{}", text=True, env=env, capture_output=True)
            assert r.returncode == 0, (path, r.stderr)
