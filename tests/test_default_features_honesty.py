"""The default-feature honesty gate (perf program W1-d, program rule 8).

Owner rule: no feature silently dead at the default config. The gate
walks every ``enabled`` flag in ``get_default_config()`` AND the
packaged ``config.yaml`` and enforces three properties on the flags
that are ON:

1. the flag has a declaration row in ``config_backend_matrix`` (the
   same reader-grep contract every other key lives under),
2. a block whose ``backend`` selector is None is NOT ON — that is the
   banned silently-dead state (the reranking ``enabled: true`` +
   ``backend: null`` state this gate exists to kill),
3. the defaults file and the packaged config agree on the ON set.

An OFF flag carries no honesty obligation (the disabled state is the
honest state); the docs name how to enable each one.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from corpus_kb.config import get_default_config
from corpus_kb.config_backend_matrix import declared_leaf_keys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))  # mirror tests/conftest.py pinning

PACKAGED = ROOT / "src" / "corpus_kb" / "config.yaml"


def _walk_enabled(config: dict[str, object]) -> dict[str, tuple[bool, dict[str, object]]]:
    """Every ``enabled`` flag: {feature path: (is_on, the whole block)}."""
    found: dict[str, tuple[bool, dict[str, object]]] = {}

    def walk(node: object, path: str) -> None:
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            sub = f"{path}.{key}" if path else key
            if key == "enabled" and isinstance(value, bool) and isinstance(node, dict):
                found[sub[: -len(".enabled")]] = (value, node)
            else:
                walk(value, sub)

    walk(config, "")
    return found


def _on_paths(config: dict[str, object]) -> set[str]:
    out: set[str] = set()
    for path, entry in _walk_enabled(config).items():
        on, _block = entry
        if on:
            out.add(path)
    return out


def test_on_sets_agree_between_defaults_and_packaged() -> None:
    defaults = _on_paths(get_default_config())
    packaged = _on_paths(yaml.safe_load(PACKAGED.read_text(encoding="utf-8")))
    assert defaults == packaged, (
        "the defaults file and the packaged config disagree on which"
        " features are ON: " + str(sorted(defaults ^ packaged))
    )


def test_every_on_feature_has_a_matrix_row() -> None:
    keys = declared_leaf_keys()
    missing = []
    for path, (on, block) in _walk_enabled(get_default_config()).items():
        if not on:
            continue
        needed = (
            [f"{path}.enabled", f"{path}.backend"] if "backend" in block else [f"{path}.enabled"]
        )
        for leaf in needed:
            if leaf not in keys:
                missing.append(leaf)
    assert not missing, "ON features missing from the declaration matrix: " + str(missing)


def test_no_on_feature_has_a_null_backend() -> None:
    """The banned silently-dead state: enabled: true + backend: None."""
    dead = []
    for path, (on, block) in _walk_enabled(get_default_config()).items():
        if on and "backend" in block and block.get("backend") is None:
            dead.append(path)
    for path, (on, block) in _walk_enabled(
        yaml.safe_load(PACKAGED.read_text(encoding="utf-8"))
    ).items():
        if on and "backend" in block and block.get("backend") is None:
            dead.append("packaged:" + path)
    assert not dead, (
        "enabled: true with backend: null silently degrades — flip the"
        " default or give it a backend (see docs/ADMIN.md): " + str(sorted(dead))
    )


def test_packaged_yaml_file_exists() -> None:
    assert PACKAGED.is_file()
