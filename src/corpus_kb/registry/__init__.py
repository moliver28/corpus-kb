"""The one register package (seam R1): surfaces, capabilities, methods.

Every register kind lives here, and :mod:`corpus_kb.registry.discovery`
is the ONE query seam over them. ``surfaces`` holds the research/coding
command rows (stdlib-only, path-loadable). ``capabilities`` holds the
machine-capability table (probes stay lazy). ``methods`` stays
domain-owned in ``analysis``; the seam indexes it read-only.
"""

from __future__ import annotations
