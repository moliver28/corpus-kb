"""The layout-aware dependency install step (perf program W1-a item 3).

End users get a plain non-editable package install; contributors opt
into the editable dev extra with ``--with-dev`` on ``corpus-kb setup``.
Split out of ``setup_steps.py`` so that file stays under its size
ceiling; ``install.py`` imports the function from here.
"""

from __future__ import annotations

import subprocess
import sys


def install_python_deps(with_dev: bool = False) -> int:
    """Install the package (or the dev extra with ``--with-dev``).

    The default is a plain non-editable install, layout-aware through
    ``install_layout`` (clone: ``pip install .``; wheel/pipx: ``pip
    install corpus-kb``). ``--with-dev`` restores the editable dev
    install for contributors.
    """
    from corpus_kb.install_layout import extra_install_cwd, is_clone_layout

    clone = is_clone_layout()
    if with_dev:
        args = (
            [sys.executable, "-m", "pip", "install", "-e", ".[dev]"]
            if clone
            else [sys.executable, "-m", "pip", "install", "corpus-kb[dev]"]
        )
    else:
        args = (
            [sys.executable, "-m", "pip", "install", "."]
            if clone
            else [sys.executable, "-m", "pip", "install", "corpus-kb"]
        )
    print(f"\n[Step 1/5] Installing Python dependencies: {' '.join(args[3:])}...")
    result = subprocess.run(args, cwd=extra_install_cwd())
    return result.returncode


__all__ = ["install_python_deps"]
