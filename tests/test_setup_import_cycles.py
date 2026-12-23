"""Regression pin for issue #458: the _setup family stays acyclic.

CodeQL (``py/cyclic-import``) counts every import as a dependency edge:
module level, function level, TYPE_CHECKING guards, and
``importlib.import_module`` calls with a literal name. This test mirrors
that over the whole ``corpus_kb`` package with :mod:`ast`, then asserts no
cycle contains a ``_setup`` module, so a re-introduced seam cycle fails
here before CodeQL runs.

The smoke tests import each previously cyclic pair in a fresh
interpreter, one process per order. A partial-module failure only shows
on a fresh import, so in-process re-imports would not pin the order.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
PACKAGE_DIR = SRC_DIR / "corpus_kb"
SETUP_PREFIX = "corpus_kb._setup"

#: One pair per cycle family that issue #472 broke. Each is imported in
#: both orders in fresh interpreters. Add a pair when you break a cycle.
PREVIOUSLY_CYCLIC_PAIRS: list[tuple[str, str]] = [
    ("install", "doctor_report"),
    ("install", "setup_common"),
    ("install", "setup_pull_pair"),
    ("install", "setup_pulls"),
    ("install", "setup_stack"),
    ("install", "setup_steps"),
    ("install", "setup_duckdb"),
    ("setup_stack", "setup_steps"),
    ("doctor_research", "doctor_env"),
    ("doctor_research", "doctor_reranker"),
]


def _module_name(path: Path) -> str:
    """The dotted module name for one source file (``__init__`` folds up)."""
    parts = list(path.relative_to(SRC_DIR).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _import_targets(module: str, node: ast.AST, is_package: bool) -> list[str]:
    """Every module name one AST node imports (static and literal dynamic)."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        if node.level:
            base = module if is_package else module.rpartition(".")[0]
            for _ in range(node.level - 1):
                base = base.rpartition(".")[0]
        else:
            base = ""
        root = f"{base}.{node.module}" if node.module and base else (node.module or base)
        return [root, *(f"{root}.{alias.name}" for alias in node.names)]
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute):
            called = func.attr
        elif isinstance(func, ast.Name):
            called = func.id
        else:
            return []
        first = node.args[0] if node.args else None
        if (
            called in {"import_module", "__import__"}
            and isinstance(first, ast.Constant)
            and isinstance(first.value, str)
        ):
            return [first.value]
    return []


def _resolve(target: str, modules: dict[str, Path]) -> str | None:
    """The longest imported module prefix that exists in ``modules``."""
    parts = target.split(".")
    while parts:
        candidate = ".".join(parts)
        if candidate in modules:
            return candidate
        parts.pop()
    return None


def _module_edges() -> dict[str, set[str]]:
    """Map each corpus_kb module to the modules it imports, all scopes."""
    modules = {_module_name(path): path for path in PACKAGE_DIR.rglob("*.py")}
    edges: dict[str, set[str]] = {}
    for name, path in modules.items():
        targets: set[str] = set()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            for raw in _import_targets(name, node, path.name == "__init__.py"):
                resolved = _resolve(raw, modules)
                if resolved is not None and resolved != name:
                    targets.add(resolved)
        edges[name] = targets
    return edges


def _strongly_connected_components(edges: dict[str, set[str]]) -> list[set[str]]:
    """Tarjan SCC over the import graph (iterative; no recursion limit)."""
    index_of: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[set[str]] = []
    counter = 0

    for root in sorted(edges):
        if root in index_of:
            continue
        work = [(root, iter(sorted(edges.get(root, ()))))]
        index_of[root] = lowlink[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in edges:
                    continue
                if child not in index_of:
                    index_of[child] = lowlink[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(edges.get(child, ())))))
                    advanced = True
                    break
                if child in on_stack:
                    lowlink[node] = min(lowlink[node], index_of[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index_of[node]:
                component: set[str] = set()
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.add(member)
                    if member == node:
                        break
                components.append(component)
    return components


def _describe_cycles(edges: dict[str, set[str]], components: list[set[str]]) -> str:
    """Render each cyclic component with its internal edges."""
    lines = []
    for component in sorted(components, key=sorted):
        lines.append("cycle among: " + ", ".join(sorted(component)))
        for member in sorted(component):
            for target in sorted(edges.get(member, ()) & component):
                lines.append(f"  {member} -> {target}")
    return "\n".join(lines)


def test_setup_import_graph_has_no_cycles() -> None:
    """No import cycle in corpus_kb contains a _setup module."""
    edges = _module_edges()
    components = _strongly_connected_components(edges)
    cyclic = [
        component
        for component in components
        if len(component) > 1 and any(member.startswith(SETUP_PREFIX) for member in component)
    ]
    assert not cyclic, f"import cycles found:\n{_describe_cycles(edges, cyclic)}"


def test_setup_modules_import_in_both_orders() -> None:
    """Each previously cyclic pair imports clean in a fresh interpreter."""
    env = dict(os.environ)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing}" if existing else str(SRC_DIR)
    for first, second in PREVIOUSLY_CYCLIC_PAIRS:
        for order in ((first, second), (second, first)):
            code = f"import corpus_kb._setup.{order[0]}\nimport corpus_kb._setup.{order[1]}\n"
            result = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                env=env,
                timeout=120,
                check=False,
            )
            assert result.returncode == 0, (
                f"import order {order[0]} -> {order[1]} failed:\n{result.stdout}\n{result.stderr}"
            )
