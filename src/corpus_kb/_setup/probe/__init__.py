"""Layered install probe (design §4.1, §14; latency-plan Wave 0).

Measures the machine once at setup time and writes three canonical
files: ``machine.json`` (machine facts, byte-identical),
``machine_timings.json`` (timing trials, never byte-compared) and
``kernel_bindings.json`` (what won, with the deciding rules). Run it
with ``python -m corpus_kb._setup.probe`` or call
:func:`corpus_kb._setup.probe.collect.run_probe` from the setup stack.
"""

from corpus_kb._setup.probe.collect import ProbeResult, run_probe

__all__ = ["ProbeResult", "run_probe"]
