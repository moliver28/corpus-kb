"""The models support package (perf program W1-d).

``registry`` declares every model the shipped config can need (kinds,
providers, native widths, RAM and disk costs). ``ops`` implements the
three operations behind the ``corpus-kb models`` family: list installed
state, pull one target (Ollama tag, HuggingFace weights, or a pip
extra through the layout-aware installer), and flip the configured
model through the ONE config write-back seam after the dimension
guard. The tools layer (``tools/models_tools.py``) owns the envelopes;
every surface routes through it.
"""

from __future__ import annotations

from corpus_kb.models.registry import REGISTRY, ModelSpec, spec_for

__all__ = ["REGISTRY", "ModelSpec", "spec_for"]
