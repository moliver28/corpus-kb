#!/usr/bin/env python3
"""Footprint probe (Corpus-kb design F0): the measuring instrument.

Three legs, each in a fresh venv with the built wheel, per the design's
leg text:

  BARE     nothing present; fake `ollama` exits 1; recording proxy 502s
           everything but the package index; install, setup, start, one
           ingest, one search; CORPUS_KB_UI_OPEN=0 plus one E8 variant.
  PRESENT  stub Ollama answers /api/tags + /api/embed; fake binary is
           the pull counter; caches pre-filled; 0 pulls/installs/
           downloads asserted.
  IDLE     server started, 60 s of silence, gateway read counter before
           vs after through the reserved `server_info` identity.

`--check` compares the gated rows with the `footprint` block in
scripts/quality-baselines.json: `_max` rows are ceilings (bytes/seconds,
wide), plain rows are exact counts. It prints one table (leg, stage,
metric, value, ceiling, verdict), writes one report JSON per leg under
--report-dir, and exits 1 on any FAIL. PyPI unreachable prints one SKIP
line and exits 0 (the pypi-smoke honesty pattern).
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import tempfile
from pathlib import Path
from footprint_legs import LegContext

import footprint_lib as flib
import footprint_server as fsrv
from footprint_bare import bare_leg
from footprint_idle import idle_leg
from footprint_present import present_leg
from footprint_monitor import build_wheel

DEFAULT_PORT = 8911
PYPI_PROBE_HOST = ("pypi.org", 443)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """The probe's small flag set."""
    parser = argparse.ArgumentParser(description="Corpus-kb footprint probe (design F0)")
    parser.add_argument(
        "--legs",
        default="bare,present,idle",
        help="Comma list from bare, present, idle (default: all three)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="Base HTTP port for the leg servers (three legs count up)",
    )
    parser.add_argument(
        "--scratch",
        type=Path,
        default=None,
        help="Scratch root for the legs (default: a temp dir)",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=Path("footprint-reports"),
        help="Where the per-leg report JSON files land",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit 1 when any gated row fails its baseline ceiling",
    )
    return parser.parse_args(argv)


def pypi_reachable(timeout_s: float = 5.0) -> bool:
    """True when the package index answers a plain TCP connect."""
    try:
        with socket.create_connection(PYPI_PROBE_HOST, timeout=timeout_s):
            return True
    except OSError:
        return False


def run_legs(
    names: list[str], scratch: Path, port: int, report_dir: Path
) -> list[LegContext]:
    """Build the wheel once, run the legs in order, write reports."""
    wheel = build_wheel(scratch / "dist")
    print(f"footprint probe: wheel {wheel.name}")
    contexts: list[LegContext] = []
    for name in names:
        print(f"footprint probe: running leg {name} ...")
        path = report_dir / f"footprint-report-{name}.json"
        if name == "bare":
            context: LegContext = bare_leg(scratch, port, wheel)
        elif name == "present":
            context = present_leg(scratch, port, wheel)
        elif name == "idle":
            context = idle_leg(scratch, port, wheel)
        else:
            raise SystemExit(f"unknown leg '{name}' (valid: bare, present, idle)")
        path.write_text(json.dumps(context.report, indent=2, default=str), encoding="utf-8")
        print(f"footprint probe: leg {name} done, report {path}")
        contexts.append(context)
    return contexts


def print_table(contexts: list[LegContext], ceilings: dict[str, int]) -> bool:
    """The one table (leg, stage, metric, value, ceiling, verdict)."""
    all_pass = True
    header = f"{'leg':8} {'metric':48} {'value':>14} {'ceiling':>14}  verdict"
    print(header)
    print("-" * len(header))
    for context in contexts:
        for row, value in context.rows.items():
            ceiling = ceilings.get(row)
            if ceiling is None:
                print(f"{context.name:8} {row:48} {value:>14} {'-':>14}  ungated")
                continue
            verdict = flib.verdict_for(row, value, ceiling)
            if verdict == "FAIL":
                all_pass = False
            print(f"{context.name:8} {row:48} {value:>14} {ceiling:>14}  {verdict}")
    return all_pass


def main(argv: list[str] | None = None) -> int:
    """Run the legs, print the table, gate on the baselines block."""
    args = parse_args(argv)
    if not pypi_reachable():
        print(
            "SKIP: PyPI unreachable; the footprint legs need the package "
            "index for the fresh-venv installs. Nothing ran."
        )
        return 0
    scratch = args.scratch or Path(tempfile.gettempdir()) / "corpus-kb-f0"
    scratch.mkdir(parents=True, exist_ok=True)
    args.report_dir.mkdir(parents=True, exist_ok=True)
    names = [name.strip() for name in args.legs.split(",") if name.strip()]
    ceilings = flib.load_footprint_block()
    base = fsrv.pick_base_port(args.port, legs=len(names) or 1)
    if base != args.port:
        print(f"footprint probe: base port {args.port} blocked; using {base}")
    contexts = run_legs(names, scratch, base, args.report_dir)
    all_pass = print_table(contexts, ceilings)
    if args.check and not all_pass:
        print("footprint probe: FAIL (gated row(s) over ceiling or off exact)")
        return 1
    print("footprint probe: PASS" if args.check else "footprint probe: report-only run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
