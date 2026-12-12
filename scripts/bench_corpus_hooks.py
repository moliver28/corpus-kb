"""Benchmark the corpus-rag hook commands in a plain folder. Exit 1 when a median is above its budget.

Model free. It times the hook command from hooks.json as a shell runs it, in a deep folder that is
not a corpus and not a research folder. The baseline is `sh -c 'exit 0'` (the hook spawn with no plugin).
Budgets: tool hooks (shell guard only) 20 ms median over 50 runs; SessionStart and UserPromptSubmit
(Python runs) 100 ms median over 20 runs.
"""
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent / "plugins" / "corpus-rag"
HOOKS = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
TOOL_BUDGET_MS, PY_BUDGET_MS = 20.0, 100.0


def command(event):
    return HOOKS[event][0]["hooks"][0]["command"]


def time_ms(cmd, cwd, env, stdin, runs):
    out = []
    for i in range(runs + 3):
        t = time.perf_counter()
        r = subprocess.run(["sh", "-c", cmd], cwd=cwd, env=env, input=stdin, capture_output=True, text=True)
        dt = (time.perf_counter() - t) * 1000
        if r.returncode != 0 or r.stdout:
            raise SystemExit(f"hook printed or failed in a plain folder: rc={r.returncode} out={r.stdout!r}")
        if i >= 3:
            out.append(dt)
    return out


def main():
    with tempfile.TemporaryDirectory() as tmp:
        deep = Path(tmp, "a", "b", "c", "d", "e")
        deep.mkdir(parents=True)
        state = Path(tmp, "state")
        state.mkdir()
        env = {"PATH": os.environ["PATH"], "HOME": tmp, "CLAUDE_PLUGIN_ROOT": str(PLUGIN),
               "CORPUS_KB_STATE_DIR": str(state)}
        payload = json.dumps({"session_id": "bench", "cwd": str(deep), "source": "startup", "prompt": "hello",
                              "tool_name": "Bash", "tool_input": {"command": "ls"}})
        base = statistics.median(time_ms("exit 0", deep, env, "", 50))
        rows = [("baseline sh -c exit 0", base, None, None)]
        failed = False
        for event, runs, budget in (("PreToolUse", 50, TOOL_BUDGET_MS), ("PostToolUse", 50, TOOL_BUDGET_MS),
                                    ("SessionStart", 20, PY_BUDGET_MS), ("UserPromptSubmit", 20, PY_BUDGET_MS)):
            med = statistics.median(time_ms(command(event), deep, env, payload, runs))
            rows.append((f"{event} ({runs} runs)", med, base, budget))
            failed |= med > budget
        for name, med, b, budget in rows:
            net = "" if b is None else f"  net {med - b:6.1f} ms  budget {budget:.0f} ms  {'FAIL' if med > budget else 'ok'}"
            print(f"{name:28s} median {med:6.1f} ms{net}")
        return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
