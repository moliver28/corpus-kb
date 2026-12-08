"""Law 2 gate (moving-parts F1) + the W4 key lockstep (degraded W4-6).

Law 2: no provision call runs outside the capability table. This gate
reads the AST (text matching hits fix-line strings), counts CALL SITES
of the section-5 verbs outside ``src/corpus_kb/registry/capabilities/``,
and compares with ``capability_gate.call_sites_max`` in
``scripts/quality-baselines.json`` — down only, 19 at F1 landing, 0 at
the end. Patterns: ``pip install`` (argv + pip API form), ``ollama
pull``, ``docker pull``, ``docker compose up``, ``apt-get install``,
``git clone``, ``uv sync``, ``snapshot_download``, ``hf_hub_download``,
``from_pretrained``, and an ``INSTALL``-prefixed string in ``execute``.
Scope: shipped runtime Python — ``src/corpus_kb/`` (minus
``registry/capabilities/``) plus ``plugins/corpus-rag/`` minus tests.

W4 lockstep (stdlib AST, ``_capability_lockstep.py``): every ``Row(...)``
in the capability package declares ``ollama_class``/``needs_vectors``
with valid values (missing key = undeclared row, a stray key or an
invalid value fails); the pinned ``_BRIDGE`` names in ``op_classes.py``
must be catalogue op names. The full per-op set equality rides the unit
tests. Stdlib only.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: argv-token sequences (contiguous subsequence of the literal prefix).
ARGV_PATTERNS: tuple[tuple[str, ...], ...] = (
    ("pip", "install"),
    ("ollama", "pull"),
    ("docker", "pull"),
    ("docker", "compose", "up"),
    ("apt-get", "install"),
    ("git", "clone"),
    ("uv", "sync"),
)

#: Call-name patterns: attribute or bare name, exactly.
CALL_NAME_PATTERNS: frozenset[str] = frozenset(
    {"snapshot_download", "hf_hub_download", "from_pretrained"}
)

#: The pip Python-API forms (``pip.main`` / ``pip._internal.main`` calls).
PIP_API_ATTRS: frozenset[str] = frozenset({"main"})
PIP_API_ROOTS: frozenset[str] = frozenset({"pip", "_internal"})

BASELINE_PATH = REPO_ROOT / "scripts" / "quality-baselines.json"
SCAN_ROOTS: tuple[Path, ...] = (
    REPO_ROOT / "src" / "corpus_kb",
    REPO_ROOT / "plugins" / "corpus-rag",
)
# "tests": the plugin test tree (fakes that never run on a user machine).
# "capabilities": the capability table by dir name — it covers
# src/corpus_kb/registry/capabilities/ after the R1 registry seam move.
EXCLUDED_DIRS: frozenset[str] = frozenset({"capabilities", "__pycache__", "ui_dist", "tests"})


def _literal_tokens(node: ast.expr) -> list[str]:
    """The string constants of a List/Tuple literal, in source order.

    Non-constant elements (names, f-strings, stars) are skipped, not
    stopping at the first one: an argv like ``[exe, "-m", "pip",
    "install", target]`` still yields the ``pip install`` pair.
    """
    if not isinstance(node, ast.List | ast.Tuple):
        return []
    tokens: list[str] = []
    for element in node.elts:
        if isinstance(element, ast.Constant) and isinstance(element.value, str):
            tokens.append(element.value)
    return tokens


def _has_subsequence(haystack: list[str], needle: tuple[str, ...]) -> bool:
    if len(needle) > len(haystack):
        return False
    for start in range(len(haystack) - len(needle) + 1):
        if tuple(haystack[start : start + len(needle)]) == needle:
            return True
    return False


def _is_pip_api_call(node: ast.Call) -> bool:
    """True for ``pip.main(...)`` / ``pip._internal.main(...)`` calls."""
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in PIP_API_ATTRS:
        return False
    parts: list[str] = []
    walker: ast.expr = func.value
    while isinstance(walker, ast.Attribute):
        parts.append(walker.attr)
        walker = walker.value
    if isinstance(walker, ast.Name):
        parts.append(walker.id)
    parts.reverse()
    # pip.main / pip._internal.main: the value chain must root at "pip"
    # (func.attr == "main" is already guaranteed by the caller).
    return bool(parts) and parts[0] == "pip"


def _argv_match(tokens: list[str]) -> str | None:
    """The argv pattern these literal tokens hit, or None."""
    for pattern in ARGV_PATTERNS:
        if _has_subsequence(tokens, pattern):
            return " ".join(pattern)
    return None


def _call_matches(node: ast.Call) -> str | None:
    """The pattern name this call site hits, or None."""
    name_parts: list[str] = []
    func = node.func
    if isinstance(func, ast.Attribute):
        name_parts.append(func.attr)
    elif isinstance(func, ast.Name):
        name_parts.append(func.id)
    if name_parts and name_parts[0] in CALL_NAME_PATTERNS:
        return name_parts[0]
    if _is_pip_api_call(node):
        return "pip-api"
    for arg in (*node.args, *(kw.value for kw in node.keywords)):
        match = _argv_match(_literal_tokens(arg))
        if match is not None:
            return match
    return None


def _execute_install_sql(node: ast.Call) -> bool:
    """True for ``execute("INSTALL ...")``-style calls (DuckDB)."""
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr != "execute":
        return False
    for arg in node.args:
        text = arg.value if isinstance(arg, ast.Constant) else ""
        if isinstance(text, str) and text.lstrip().upper().startswith("INSTALL"):
            return True
    return False


def count_file(path: Path) -> dict[str, int]:
    """One file's call-site counts per pattern."""
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"capability-gate: cannot read {path}: {exc}", file=sys.stderr)
        return {}
    return count_source(source, filename=str(path))


def count_source(source: str, filename: str = "<string>") -> dict[str, int]:
    """One source text's call-site counts per pattern.

    Counted once per site: a call whose arguments carry an argv literal
    (``subprocess.run(["ollama", "pull", tag])``), a call-name hit
    (``from_pretrained``), the pip API form, an ``INSTALL`` SQL literal
    in an ``execute`` call, or a bare argv List/Tuple built for a later
    run (the returned/stored command forms).
    """
    counts: dict[str, int] = {}
    covered_lists: set[int] = set()
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        print(f"capability-gate: cannot parse {filename}: {exc}", file=sys.stderr)
        return counts
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            pattern = _call_matches(node)
            if pattern is None and _execute_install_sql(node):
                pattern = "INSTALL"
            if pattern is not None:
                counts[pattern] = counts.get(pattern, 0) + 1
                for arg in (*node.args, *(kw.value for kw in node.keywords)):
                    if isinstance(arg, ast.List | ast.Tuple):
                        covered_lists.add(id(arg))
            continue
        # A bare argv literal (returned or stored) is one build site.
        is_list = isinstance(node, ast.List | ast.Tuple) and id(node) not in covered_lists
        if is_list:
            match = _argv_match(_literal_tokens(node))
            if match is not None:
                counts[match] = counts.get(match, 0) + 1
    return counts


def iter_py_files() -> list[Path]:
    """The scanned files: shipped runtime Python, capabilities excluded."""
    files: list[Path] = []
    for root in SCAN_ROOTS:
        for path in sorted(root.rglob("*.py")):
            relative = path.relative_to(root)
            if any(part in EXCLUDED_DIRS for part in relative.parts[:-1]):
                continue
            files.append(path)
    return files


# The W4 key lockstep lives in its own module (250-line soft limit);
# the names re-export here for main() and the gate tests.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _capability_lockstep import bridge_lockstep_failures, row_key_lockstep_failures  # noqa: E402

__all__ = ["bridge_lockstep_failures", "count_source", "main", "row_key_lockstep_failures"]


def main(argv: list[str] | None = None) -> int:
    """Count, compare with the ceiling, print one line per hit."""
    total_counts: dict[str, int] = {}
    per_file: dict[str, dict[str, int]] = {}
    for path in iter_py_files():
        counts = count_file(path)
        if counts:
            per_file[str(path.relative_to(REPO_ROOT))] = counts
            for pattern, count in counts.items():
                total_counts[pattern] = total_counts.get(pattern, 0) + count
    total = sum(total_counts.values())
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    ceiling = int(baseline.get("capability_gate", {}).get("call_sites_max", 0))
    print(f"capability-gate: {total} provision call site(s) outside registry/capabilities/")
    for pattern in sorted(total_counts):
        print(f"  {pattern}: {total_counts[pattern]}")
    for file_name in sorted(per_file):
        detail = ", ".join(f"{p} x{n}" for p, n in sorted(per_file[file_name].items()))
        print(f"  {file_name}: {detail}")
    failures = row_key_lockstep_failures() + bridge_lockstep_failures()
    if total > ceiling:
        print(
            f"capability-gate: FAIL - {total} call site(s) exceed the"
            f" ceiling {ceiling}. Route the provision through"
            " src/corpus_kb/registry/capabilities/, or lower the ceiling in the"
            " PR that shrinks the code."
        )
        return 1
    if failures:
        print("capability-gate: FAIL - key lockstep:")
        for line in failures:
            print(f"  {line}")
        return 1
    print(f"capability-gate: OK (ceiling {ceiling}; it moves down only)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
