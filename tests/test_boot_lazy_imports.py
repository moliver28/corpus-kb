"""The boot-path lazy-import structure test (latency pass Wave 0c).

A cold interpreter imports the boot-path module graph exactly the way
the server boots, then asserts the heavy parse/model chains never
reached ``sys.modules``: ``unstructured``, ``spacy``, and the spaCy
model package load in the partition path, on first use — never at
import. ``scripts/boot_latency_gate.py`` enforces the same rule as a
stdlib AST scan on every gate run; this test pins the runtime behavior
the scan guards.
"""

from __future__ import annotations

import subprocess
import sys

_PROBE = (
    "import sys\n"
    "import corpus_kb.api.http  # the boot-path module graph\n"
    "heavy = sorted(\n"
    "    root\n"
    "    for root in ('unstructured', 'spacy', 'en_core_web_sm')\n"
    "    if any(name == root or name.startswith(root + '.') for name in sys.modules)\n"
    ")\n"
    "print('HEAVY:' + ','.join(heavy))\n"
)


def test_boot_path_imports_never_reach_the_heavy_chains() -> None:
    """The boot import leaves unstructured/spacy absent from sys.modules."""
    result = subprocess.run(
        [sys.executable, "-I", "-c", _PROBE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, f"the boot-path import failed: {result.stderr[-2000:]}"
    marker = next((line for line in result.stdout.splitlines() if line.startswith("HEAVY:")), "")
    heavy = marker.removeprefix("HEAVY:")
    assert heavy == "", f"the boot import pulled heavy chains into sys.modules: {heavy}"
