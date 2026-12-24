#!/usr/bin/env python3
"""UX contract lock gate (issue #663, zero-drift rule 10).

One snapshot set over every user-visible surface: CLI help tree, HTTP
routes + OpenAPI + error bodies, socket methods + envelopes, MCP tool
table, both config.yaml defaults, and the SPA DOM/state snapshot. The
gate fails on any unblessed surface change. Bless an intentional change
in the same PR with ``python scripts/ux_lock.py --write`` (the diff is
visible in review).
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

# Direct invocation (``python scripts/ux_lock.py``) puts scripts/ on
# sys.path; add the repo root so the sibling module import resolves.
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.ux_lock_surfaces import ROOT, build_snapshots, json_text

SNAPSHOT_DIR = ROOT / "tests" / "fixtures" / "ux_lock"
UI_TEST = "src/uxContract.test.tsx"
UI_MARKER = "UX_LOCK_UI_JSON:"


def _pnpm_command() -> list[str]:
    """The pnpm command line, with a clear error when pnpm is absent."""
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        raise RuntimeError("pnpm is not on PATH; run poe ui-install and install Node/pnpm.")
    return [pnpm, "-C", "ui_src", "exec", "vitest", "run", UI_TEST]


def run_ui_snapshot(write: bool) -> str | None:
    """Write or check the UI DOM/state snapshot; return failure text or None."""
    node_modules = ROOT / "ui_src" / "node_modules"
    if not node_modules.is_dir():
        return "ui_src/node_modules is missing; run poe ui-install first."
    command = [*_pnpm_command(), "--reporter=verbose", "--silent=false"]
    env = dict(os.environ)
    if write:
        env["VITE_UX_LOCK_EMIT"] = "1"
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    if write:
        marker = next(
            (line for line in result.stdout.splitlines() if line.startswith(UI_MARKER)),
            None,
        )
        if result.returncode != 0 or marker is None:
            return f"ui snapshot emit failed:\n{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
        payload = json.loads(marker[len(UI_MARKER) :])
        (SNAPSHOT_DIR / "ui.json").write_text(json_text(payload), encoding="utf-8")
        return None
    if result.returncode != 0:
        output = (result.stdout + result.stderr).strip()
        return f"ui.json: snapshot drift or test error\n{output[-4000:]}"
    return None


def compare_snapshots(snapshots: dict[str, str], snapshot_dir: Path | None = None) -> list[str]:
    """Compare live snapshot texts against the committed set; return drift reports."""
    target = SNAPSHOT_DIR if snapshot_dir is None else snapshot_dir
    drift: list[str] = []
    for name in sorted(snapshots):
        path = target / name
        if not path.exists():
            drift.append(f"{name}: missing snapshot; run python scripts/ux_lock.py --write")
            continue
        committed = path.read_text(encoding="utf-8")
        live = snapshots[name]
        if committed == live:
            continue
        diff = list(
            difflib.unified_diff(
                committed.splitlines(),
                live.splitlines(),
                fromfile=f"committed/{name}",
                tofile=f"live/{name}",
                lineterm="",
            )
        )
        shown = "\n".join(diff[:80])
        drift.append(f"{name}: snapshot drift\n{shown}")
    return drift


def main(argv: list[str] | None = None) -> int:
    """Run the gate (default) or bless the live snapshots with --write."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write", action="store_true", help="Rewrite the snapshot set from live surfaces"
    )
    args = parser.parse_args(argv)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    snapshots = build_snapshots()
    if args.write:
        for name, text in sorted(snapshots.items()):
            (SNAPSHOT_DIR / name).write_text(text, encoding="utf-8")
        error = run_ui_snapshot(write=True)
        if error is not None:
            print(f"ux-lock: FAILED\n{error}", file=sys.stderr)
            return 1
        print(f"ux-lock: wrote {len(snapshots) + 1} snapshots under {SNAPSHOT_DIR}")
        return 0
    drift = compare_snapshots(snapshots)
    ui_error = run_ui_snapshot(write=False)
    if ui_error is not None:
        drift.append(ui_error)
    if drift:
        print("ux-lock: FAILED", file=sys.stderr)
        for report in drift:
            print(report, file=sys.stderr)
        print(
            "Bless an intentional UX change with: python scripts/ux_lock.py --write",
            file=sys.stderr,
        )
        return 1
    print(f"ux-lock: OK ({len(snapshots) + 1} snapshots)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
