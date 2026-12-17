"""Run the install probe from the command line: ``python -m`` entry.

This is a setup-time tool, not a user-facing CLI command: it writes
``machine.json``, ``machine_timings.json`` and ``kernel_bindings.json``
and prints where they went. A missing sensor is never an error; the
exit code is 0.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from corpus_kb._setup.probe.collect import run_probe


def main(argv: list[str] | None = None) -> int:
    """Parse flags, run the probe, print a short plain-English report."""
    parser = argparse.ArgumentParser(
        prog="python -m corpus_kb._setup.probe",
        description="Measure this machine and write the install probe files.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Folder for the probe artifact files.",
    )
    parser.add_argument(
        "--skip-trials",
        action="store_true",
        help="Skip the timed trials; collect the machine facts only.",
    )
    parser.add_argument(
        "--skip-degraded",
        action="store_true",
        help="Skip the degraded fixture rows (search and ingest).",
    )
    parser.add_argument(
        "--skip-boot",
        action="store_true",
        help="Skip the degraded boot rows (three engine boots plus the idle watch).",
    )
    args = parser.parse_args(argv)
    result = run_probe(
        args.out_dir,
        with_trials=not args.skip_trials,
        with_fixture_rows=not args.skip_degraded,
        with_boot_rows=not args.skip_boot,
    )
    print(f"machine.json written to {result.machine_path}")
    print(f"machine_timings.json written to {result.timings_path}")
    print(f"kernel_bindings.json written to {result.bindings_path}")
    if result.console_note:
        print(result.console_note)
    if result.skip_names:
        print("Rows skipped on this machine:")
        for name in result.skip_names:
            print(f"  {name}")
    else:
        print("No rows were skipped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
