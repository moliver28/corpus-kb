"""The plugin offers every engine extra except ``dev`` and the ``duckdb`` default.

Zero-drift pin: the offered set must equal the engine catalogue minus the
two reserved extras. Skips honestly outside a repo checkout (the
marketplace cache ships the plugin alone).
"""

from __future__ import annotations

from engine_install import BASE_EXTRAS, OPTIONAL_EXTRAS
from engine_paths import PLUGIN_ROOT

REPO = PLUGIN_ROOT.parent.parent


def test_optional_extras_cover_every_engine_extra() -> None:
    pyproject = REPO / "pyproject.toml"
    if not pyproject.is_file():
        return  # honest skip: no engine catalogue beside the plugin
    import tomllib  # stdlib on 3.11+

    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    extras = set(project["optional-dependencies"])
    assert set(OPTIONAL_EXTRAS) == extras - {"dev", "duckdb"}
    assert OPTIONAL_EXTRAS == tuple(sorted(OPTIONAL_EXTRAS))
    assert "duckdb" in BASE_EXTRAS
    assert "dev" not in OPTIONAL_EXTRAS
