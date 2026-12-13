"""The W4 key lockstep (degraded program W4-6) behind ``poe capability-gate``.

Stdlib AST only: the CI capability-gate job installs no project deps.
Two both-direction checks ride ``main``:

- every ``Row(...)`` construction in ``src/corpus_kb/registry/capabilities/``
  declares ``ollama_class``/``needs_vectors`` with contract-valid values;
  a missing key is an undeclared row, a key outside the Row contract is
  a stray key, and a literal value outside the contract's value set is
  invalid;
- the pinned ``_BRIDGE`` op names in ``op_classes.py`` must be catalogue
  op names (AST-extracted from ``contracts/catalogue*.py``). The full
  per-op set equality rides the unit tests, which run with the project
  installed.
"""

from __future__ import annotations

import ast
from pathlib import Path

#: The W4 Row keys every construction declares (degraded program W4-6)
#: and the values the contract accepts.
LOCKSTEP_KEYS: frozenset[str] = frozenset({"ollama_class", "needs_vectors"})
VALID_CLASSES: frozenset[str | None] = frozenset({None, "embed", "generate", "rerank"})
VALID_VECTORS: frozenset[object] = frozenset({None, True, False})

#: The gate package root, captured at import: the lockstep reads the
#: real capability package even when tests monkeypatch ``REPO_ROOT``.
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
CAPABILITIES_DIR = PACKAGE_ROOT / "src" / "corpus_kb" / "registry" / "capabilities"
CONTRACTS_DIR = PACKAGE_ROOT / "src" / "corpus_kb" / "contracts"

#: The pinned op-name literals in ``op_classes.py`` (the derivation's
#: bridge). The gate reads the literal, never imports the package.
OP_CLASSES_REL = Path("src") / "corpus_kb" / "registry" / "capabilities" / "op_classes.py"

__all__ = [
    "CAPABILITIES_DIR",
    "CONTRACTS_DIR",
    "LOCKSTEP_KEYS",
    "OP_CLASSES_REL",
    "PACKAGE_ROOT",
    "VALID_CLASSES",
    "VALID_VECTORS",
    "bridge_lockstep_failures",
    "row_key_lockstep_failures",
]


def _row_contract_fields(base_source: str) -> set[str]:
    """The ``Row`` dataclass field names, from base.py's AST."""
    tree = ast.parse(base_source, filename="base.py")
    fields: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "Row":
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    fields.add(stmt.target.id)
    return fields


def _module_dict_values(tree: ast.Module, name: str) -> list[object] | None:
    """One module-level dict literal's values, or ``None`` when absent.

    The lockstep validates the map a dynamic ``ollama_class=`` value
    reads from, so a map-based model row stays checkable statically.
    """
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            if (
                isinstance(target, ast.Name)
                and target.id == name
                and isinstance(node.value, ast.Dict)
            ):
                return [
                    element.value
                    for element in node.value.values
                    if isinstance(element, ast.Constant)
                ]
    return None


def _lockstep_value_ok(keyword: ast.keyword, module_literals: dict[str, list[object]]) -> bool:
    """True when the keyword's value fits the contract.

    A constant checks directly; a ``NAME.get(...)`` expression checks
    when the named module dict literal holds only contract values.
    Anything else is dynamic and fails.
    """
    value = keyword.value
    if isinstance(value, ast.Constant):
        return (
            value.value in VALID_CLASSES
            if keyword.arg == "ollama_class"
            else value.value in VALID_VECTORS
        )
    if isinstance(value, ast.Call) and keyword.arg == "ollama_class":
        func = value.func
        if isinstance(func, ast.Attribute) and func.attr == "get":
            receiver = func.value
            if isinstance(receiver, ast.Name):
                literal = module_literals.get(receiver.id)
                if literal is not None:
                    return all(element in VALID_CLASSES for element in literal)
    return False


def row_key_lockstep_failures() -> list[str]:
    """Both-direction key lockstep over the package's Row constructions.

    A construction missing ``ollama_class``/``needs_vectors`` is an
    undeclared row; a key outside the Row contract is a stray key; a
    literal value outside the contract's value set is invalid. Each
    failure line names the file, the line, and the direction.
    """
    base_path = CAPABILITIES_DIR / "base.py"
    if not base_path.exists():
        return []
    contract_fields = _row_contract_fields(base_path.read_text(encoding="utf-8"))
    failures: list[str] = []
    for py_path in sorted(CAPABILITIES_DIR.glob("*.py")):
        try:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        except SyntaxError:
            continue
        relative = py_path.relative_to(CAPABILITIES_DIR)
        literals = _module_dict_values(tree, "_CLASS_BY_MODEL_KIND")
        module_literals = {"_CLASS_BY_MODEL_KIND": literals} if literals is not None else {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_row = (isinstance(func, ast.Name) and func.id == "Row") or (
                isinstance(func, ast.Attribute) and func.attr == "Row"
            )
            if not is_row:
                continue
            keys: set[str] = set()
            for keyword in node.keywords:
                if keyword.arg is None:
                    continue
                keys.add(keyword.arg)
                if keyword.arg not in contract_fields:
                    failures.append(
                        f"{relative}: stray key {keyword.arg!r} at line {node.lineno}"
                        " (outside the Row contract)"
                    )
                    continue
                if keyword.arg in LOCKSTEP_KEYS and not _lockstep_value_ok(
                    keyword, module_literals
                ):
                    failures.append(
                        f"{relative}: invalid {keyword.arg} value at line {node.lineno}"
                    )
            missing = sorted(LOCKSTEP_KEYS - keys)
            if missing:
                failures.append(
                    f"{relative}: undeclared row at line {node.lineno}: missing"
                    f" {', '.join(missing)}"
                )
    return failures


def _literal_dict_keys(source: str, assign_name: str) -> list[str]:
    """The string keys of one pinned dict literal in a module's AST."""
    tree = ast.parse(source)
    keys: list[str] = []
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        for target in targets:
            if (
                isinstance(target, ast.Name)
                and target.id == assign_name
                and isinstance(node.value, ast.Dict)
            ):
                for key in node.value.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        keys.append(key.value)
    return keys


def _catalogue_op_names() -> set[str]:
    """The catalogue op names, AST-extracted from contracts/catalogue*.py."""
    names: set[str] = set()
    for py_path in sorted(CONTRACTS_DIR.glob("catalogue*.py")):
        try:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_operation = (isinstance(func, ast.Name) and func.id == "Operation") or (
                isinstance(func, ast.Attribute) and func.attr == "Operation"
            )
            if not is_operation:
                continue
            for keyword in node.keywords:
                if keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
                    value = keyword.value.value
                    if isinstance(value, str):
                        names.add(value)
    return names


def bridge_lockstep_failures() -> list[str]:
    """The pinned ``_BRIDGE`` op names must all be catalogue op names."""
    source_path = PACKAGE_ROOT / OP_CLASSES_REL
    if not source_path.exists():
        return [f"{OP_CLASSES_REL}: missing (the W4 op-annotation derivation)"]
    keys = _literal_dict_keys(source_path.read_text(encoding="utf-8"), "_BRIDGE")
    catalogue = _catalogue_op_names()
    return [
        f"{OP_CLASSES_REL}: stray bridge op {name!r} (not a catalogue op name)"
        for name in sorted(set(keys) - catalogue)
    ]
