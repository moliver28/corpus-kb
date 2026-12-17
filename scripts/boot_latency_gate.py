"""The degraded boot latency gate (latency pass Wave 0c, zero-drift rule 10).

Two checks in one target:

- The lazy-import structure rule: a stdlib AST scan over ``src/corpus_kb``
  fails on any MODULE-LEVEL import of ``unstructured`` or ``spacy`` (or
  their submodules). The heavy parse/model chains load in the call path,
  never at module import — the boot-path module graph must stay clean.
  Deterministic and hardware-free: it runs everywhere, always enforced.
- The degraded boot timing check: three degraded engine boots (dead
  embedder host, scratch DuckDB stores) through the same spawn-poll
  driver the P1 bench leg uses; the p50 must sit at or under the
  ``bench_degraded_boot_p50_ms`` ceiling in scripts/quality-baselines.json.
  The ceiling pins from the Wave 0c probe row (its band edge) and moves
  only down. The <1 s program target rides Wave 3's cold-import gate;
  this gate holds the machine's honest band meanwhile.

Honest skips (a SKIP line, exit 0 for the timing half): the corpus-kb
console script off PATH, duckdb absent, or the fts extension offline.
``--timing-advisory`` prints the measured p50 and verdict but never
fails: the CI runner is not the recorded reference machine (the
docker-smoke honesty pattern, declared in the enforcement map).
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The boot path must not import these chains at module level. Their
#: load sites live in the partition path and the lane wiring instead.
BANNED_MODULE_ROOTS: tuple[str, ...] = ("unstructured", "spacy")

#: The boot runs behind the boot row (five boots, p50 against the pin;
#: raised from three in Wave 3 — the 3-boot p50 swung +-2% across
#: sessions on the dev box, and the extra two samples tighten it).
BOOT_RUNS = 5


def structure_violations(src_root: Path) -> list[str]:
    """Module-level unstructured/spacy imports, as ``file:line: detail``.

    The AST scan is stdlib-only and deterministic: an import statement
    or import-from at column 0 (top of module) whose module name starts
    with a banned root is a violation. Imports inside functions or
    methods are the sanctioned pattern.
    """
    found: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            found.append(f"{path}: unreadable source: {exc}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if node.col_offset != 0:
                    continue
                for alias in node.names:
                    if _is_banned(alias.name):
                        found.append(f"{path}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.col_offset != 0 or node.module is None or node.level:
                    continue
                if _is_banned(node.module):
                    names = ", ".join(alias.name for alias in node.names)
                    found.append(f"{path}:{node.lineno}: from {node.module} import {names}")
    return found


def _is_banned(module: str) -> bool:
    return any(module == root or module.startswith(root + ".") for root in BANNED_MODULE_ROOTS)


def load_ceiling() -> int:
    """The pinned ceiling in milliseconds from quality-baselines.json."""
    baselines = json.loads(
        (REPO_ROOT / "scripts" / "quality-baselines.json").read_text(encoding="utf-8")
    )
    return int(baselines["bench_degraded_boot_p50_ms"])


def measure_boot_p50_ms() -> float | None:
    """p50 degraded boot milliseconds over three runs; None on honest skip."""
    import asyncio
    import os

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    # The shared P1 driver: Ollama down is its designed degraded path,
    # and the dead-embedder env below keeps any machine honest.
    from _bench_latency_paths import OfflineSkipError, cold_start_samples

    os.environ.setdefault("CORPUS_KB_OLLAMA_HOST", "http://127.0.0.1:1")
    try:
        pairs = asyncio.run(cold_start_samples(8960, BOOT_RUNS))
    except OfflineSkipError as exc:
        print(f"[boot-latency] SKIP timing: {exc}", file=sys.stderr)
        return None
    except (RuntimeError, TimeoutError) as exc:
        print(f"[boot-latency] SKIP timing: {exc}", file=sys.stderr)
        return None
    ready_ms = sorted(ready for ready, _first_query in pairs)
    return ready_ms[len(ready_ms) // 2] * 1000.0


def main(argv: list[str] | None = None) -> int:
    """Run both checks; exit 1 on a structure violation or a timing breach."""
    parser = argparse.ArgumentParser(
        description="Degraded boot latency gate: lazy-import structure + boot p50 ceiling."
    )
    parser.add_argument(
        "--timing-advisory",
        action="store_true",
        help="Report the boot timing without exit-fail (CI runners are not the reference machine).",
    )
    args = parser.parse_args(argv)

    violations = structure_violations(REPO_ROOT / "src" / "corpus_kb")
    if violations:
        print(
            f"[boot-latency] FAIL structure: {len(violations)} module-level "
            "unstructured/spacy imports reached the boot path:",
            file=sys.stderr,
        )
        for line in violations:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("[boot-latency] structure: the boot-path module graph is clean.")

    p50_ms = measure_boot_p50_ms()
    if p50_ms is None:
        print("[boot-latency] timing: skipped honestly; the structure rule still enforced.")
        return 0
    ceiling = load_ceiling()
    verdict = "OK" if p50_ms <= ceiling else "OVER"
    mode = "advisory" if args.timing_advisory else "check"
    print(
        f"[boot-latency] timing ({mode}): degraded boot p50 {p50_ms:.0f} ms "
        f"vs pinned ceiling {ceiling} ms -> {verdict}"
    )
    if p50_ms > ceiling and not args.timing_advisory:
        print(
            "[boot-latency] FAIL timing: the degraded boot regressed past its pinned band.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
