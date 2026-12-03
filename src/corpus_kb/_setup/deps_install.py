"""The layout-aware dependency install step (perf program W1-a item 3).

End users get a plain non-editable package install; contributors opt
into the editable dev extra with ``--with-dev`` on ``corpus-kb setup``.
Split out of ``setup_steps.py`` so that file stays under its size
ceiling; ``install.py`` and ``setup_plan.py`` share the formatter here.
"""

from __future__ import annotations

import subprocess
import sys


def package_install_args(with_dev: bool = False) -> list[str]:
    """Return the layout-aware pip argv for the package install step."""
    from corpus_kb.install_layout import extra_install_args, is_clone_layout

    if with_dev:
        return extra_install_args("dev")
    target = "." if is_clone_layout() else "corpus-kb"
    return [sys.executable, "-m", "pip", "install", target]


def package_install_command(with_dev: bool = False) -> str:
    """Return the layout-aware pip command string for setup display."""
    from corpus_kb.install_layout import extra_install_command, is_clone_layout

    if with_dev:
        return extra_install_command("dev")
    return "pip install ." if is_clone_layout() else "pip install corpus-kb"


def install_python_deps(with_dev: bool = False, *, step_label: str = "Step 2/6") -> int:
    """Install the package (or the dev extra with ``--with-dev``).

    The default is a plain non-editable install, layout-aware through
    ``install_layout`` (clone: ``pip install .``; wheel/pipx: ``pip
    install corpus-kb``). ``--with-dev`` restores the editable dev
    install for contributors.
    """
    from corpus_kb.install_layout import extra_install_cwd

    args = package_install_args(with_dev)
    command = package_install_command(with_dev)
    print(f"\n[{step_label}] Installing Python dependencies: {command}")
    result = subprocess.run(args, cwd=extra_install_cwd())
    return result.returncode


__all__ = ["install_python_deps", "package_install_args", "package_install_command"]
