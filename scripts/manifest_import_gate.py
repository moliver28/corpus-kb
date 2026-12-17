"""The generated-surface import gate (latency pass Wave 3, rule 10).

Two checks in one target:

- The lean-plane structure rule: a stdlib AST scan over
  ``src/corpus_kb/manifest`` fails on any MODULE-LEVEL import outside the
  allowed set (stdlib, ``corpus_kb.contracts*``, sibling manifest
  modules). The manifest plane derives the search family's surface
  adapters from catalogue rows; framework imports (typer, starlette) and
  handler chains load in the call path or in the owning surface modules,
  never here. Deterministic and hardware-free: runs everywhere, always
  enforced.
- The cold-import timing check: fresh interpreters import
  ``corpus_kb.manifest`` (the generated-surface import set: rows +
  engines + the catalogue validation). In-process import time, p50 over
  five runs after one warmup for the disk cache. The p50 must sit at or
  under ``bench_manifest_surface_import_p50_ms`` in
  scripts/quality-baselines.json, and the ceiling itself must stay at or
  under 300 ms — the program gate (engine plan, Wave 3: cold import
  <300 ms vs the 1,037 ms hand-written route-table wall). The ceiling
  pins from a measured dev-box run and moves only down.

No honest-skip case: both checks are offline and deterministic.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The manifest plane's allowed module-level import roots. Anything else
#: (third-party or heavy in-tree chains) is a violation: the plane stays
#: data-only at import.
ALLOWED_ROOTS: frozenset[str] = frozenset(
    {"corpus_kb.contracts", "corpus_kb.contracts.model", "corpus_kb.manifest"}
)

#: The gate plane the AST scan covers.
GATE_PACKAGE = Path("src") / "corpus_kb" / "manifest"

#: The program gate's hard ceiling (engine plan, Wave 3).
PROGRAM_CEILING_MS = 300

#: Timing protocol: one warmup (disk cache) + five measured imports.
WARMUP_RUNS = 1
TIMING_RUNS = 5

#: The ceiling key in scripts/quality-baselines.json.
CEILING_KEY = "bench_manifest_surface_import_p50_ms"


def structure_violations(package_root: Path) -> list[str]:
    """Disallowed module-level imports inside the manifest plane.

    The AST scan is stdlib-only: an import or import-from at column 0
    whose top-level module is neither stdlib nor an allowed root is a
    violation. Imports inside functions (the lazy pattern) are fine.
    """
    found: list[str] = []
    for path in sorted(package_root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            found.append(f"{path}: unreadable source: {exc}")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if node.col_offset != 0:
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if not _allowed(alias.name):
                        found.append(f"{path}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue  # relative import inside the package: allowed
                if node.module and not _allowed(node.module):
                    names = ", ".join(alias.name for alias in node.names)
                    found.append(f"{path}:{node.lineno}: from {node.module} import {names}")
    return found


def _allowed(module: str) -> bool:
    root = module.split(".")[0]
    if root in sys.stdlib_module_names:
        return True
    return any(module == allowed or module.startswith(allowed + ".") for allowed in ALLOWED_ROOTS)


def load_ceiling() -> int:
    """The pinned ceiling in milliseconds from quality-baselines.json."""
    baselines = json.loads(
        (REPO_ROOT / "scripts" / "quality-baselines.json").read_text(encoding="utf-8")
    )
    return int(baselines[CEILING_KEY])


def measure_import_p50_ms() -> float:
    """p50 in-process import time of the manifest plane, five fresh runs."""
    probe = (
        "import time; t0 = time.perf_counter(); "
        "import corpus_kb.manifest; "
        "print((time.perf_counter() - t0) * 1000.0)"
    )
    samples: list[float] = []
    for run in range(WARMUP_RUNS + TIMING_RUNS):
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            check=True,
        )
        if run >= WARMUP_RUNS:
            samples.append(float(proc.stdout.strip()))
    samples.sort()
    return samples[len(samples) // 2]


def main(argv: list[str] | None = None) -> int:
    """Run both checks; exit 1 on a structure violation or a timing breach."""
    parser = argparse.ArgumentParser(
        description="Generated-surface import gate: lean-plane structure + cold-import p50."
    )
    parser.add_argument(
        "--timing-advisory",
        action="store_true",
        help="Report the import timing without exit-fail.",
    )
    args = parser.parse_args(argv)

    violations = structure_violations(REPO_ROOT / GATE_PACKAGE)
    if violations:
        print(
            f"[manifest-import] FAIL structure: {len(violations)} module-level imports "
            "outside the lean plane:",
            file=sys.stderr,
        )
        for line in violations:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("[manifest-import] structure: the manifest plane imports data only.")

    p50_ms = measure_import_p50_ms()
    ceiling = load_ceiling()
    mode = "advisory" if args.timing_advisory else "check"
    print(
        f"[manifest-import] timing ({mode}): manifest cold import p50 {p50_ms:.0f} ms "
        f"vs pinned ceiling {ceiling} ms (program gate {PROGRAM_CEILING_MS} ms)"
    )
    if ceiling > PROGRAM_CEILING_MS:
        print(
            f"[manifest-import] FAIL ceiling: the pinned ceiling exceeds the "
            f"{PROGRAM_CEILING_MS} ms program gate; ceilings move down only.",
            file=sys.stderr,
        )
        return 1
    if p50_ms > ceiling and not args.timing_advisory:
        print(
            "[manifest-import] FAIL timing: the manifest plane import regressed "
            "past its pinned band.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
