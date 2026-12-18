"""The Wave 5 vector_scan decision rule: trial evidence in, binding out.

Split out of ``bindings.py`` (which sat past the 250-line ceiling when
the trial rules landed). The rule stays pure (D6): a measured table in,
one recorded verdict out — no files, no clocks.

Deterministic (D3/D4): a candidate is eligible only when both trial
passes cleared the 2x gate, the machine holds the prerequisite (AVX2
for the CPU row, 8 GB VRAM for the residency row), the amortized cycle
clears 2x within 1000 reads per epoch (VRAM row), and the trial ran at
the full arena scale. When both rows win, the CPU kernel is preferred:
it carries no residency cost.
"""

from __future__ import annotations

from typing import Any

from corpus_kb._setup.probe.kernel_trial import TRIAL_ROWS, VRAM_BREAK_EVEN_LIMIT, VRAM_GATE_BYTES
from corpus_kb._setup.probe.writers import is_skip

#: The gate every trial pass must clear (design §14 step 5).
MIN_WIN_RATIO = 2.0

#: The candidates in priority order; the first eligible one wins.
SCAN_PRIORITY: tuple[str, ...] = ("numba_int8_avx2", "vram_int8_fused")

#: The deciding rule text the evidence payload carries.
RULE_TEXT = (
    "A candidate wins when both passes clear 2x; the CPU kernel is preferred"
    " when both rows win, and the VRAM row must reach 2x within 1000 reads"
    " per epoch."
)


def resolve_vector_scan(measured: dict[str, Any], row: Any) -> dict[str, Any]:
    """The vector_scan binding for one machine's measured table."""
    if not isinstance(row, dict) or is_skip(row):
        return {
            "chosen": "default",
            "decided_by": "default",
            "reason": "The kernel trial did not run; the BLAS default stands.",
        }
    scale = row.get("scale")
    if not isinstance(scale, dict) or int(scale.get("rows", 0) or 0) < TRIAL_ROWS:
        return {
            "chosen": "default",
            "decided_by": "smoke",
            "reason": "The trial ran at reduced scale; the binding needs the full arena scale.",
        }
    candidates = {
        "numba_int8_avx2": row.get("numba_int8"),
        "vram_int8_fused": row.get("vram_int8_fused"),
    }
    eligible = {
        "numba_int8_avx2": _isa_avx2(measured)
        and _both_passes_clear(candidates["numba_int8_avx2"]),
        "vram_int8_fused": (
            _vram_gate_ok(measured)
            and _both_passes_clear(candidates["vram_int8_fused"])
            and _break_even_within_limit(candidates["vram_int8_fused"])
        ),
    }
    verdicts = {
        name: {
            "eligible": eligible[name],
            "margin": _candidate_margin(candidates[name], cycle_based=name == "vram_int8_fused"),
        }
        for name in SCAN_PRIORITY
    }
    for name in SCAN_PRIORITY:
        if eligible[name]:
            return {
                "chosen": name,
                "decided_by": "measured",
                "candidates": verdicts,
                "rule": RULE_TEXT,
            }
    return {
        "chosen": "default",
        "decided_by": "measured",
        "candidates": verdicts,
        "reason": "No candidate cleared its gate on this machine; the BLAS default stands.",
    }


def _both_passes_clear(candidate: Any) -> bool:
    """Both pass ratios exist and sit at or past the 2x gate."""
    if not isinstance(candidate, dict) or is_skip(candidate):
        return False
    ratios = candidate.get("ratios")
    if not isinstance(ratios, list) or not ratios:
        return False
    return all(isinstance(r, (int, float)) and r >= MIN_WIN_RATIO for r in ratios)


def _candidate_margin(candidate: Any, cycle_based: bool) -> float | None:
    """The candidate's deciding margin: op ratio, or 1000 per break-even."""
    if not isinstance(candidate, dict) or is_skip(candidate):
        return None
    if cycle_based:
        break_even = candidate.get("break_even_reads")
        if isinstance(break_even, int) and break_even > 0:
            return round(VRAM_BREAK_EVEN_LIMIT / break_even, 2)
        return None
    ratios = candidate.get("ratios")
    if isinstance(ratios, list) and ratios:
        values = [float(r) for r in ratios if isinstance(r, (int, float))]
        if values:
            return round(min(values), 2)
    return None


def _break_even_within_limit(candidate: Any) -> bool:
    """The recorded break-even sits at or under the residency limit."""
    if not isinstance(candidate, dict):
        return False
    break_even = candidate.get("break_even_reads")
    return isinstance(break_even, int) and 0 <= break_even <= VRAM_BREAK_EVEN_LIMIT


def _isa_avx2(measured: dict[str, Any]) -> bool:
    """The machine facts name AVX2 (the trial's ISA prerequisite)."""
    isa = measured.get("hardware", {}).get("isa")
    return isinstance(isa, dict) and isa.get("avx2") is True


def _vram_gate_ok(measured: dict[str, Any]) -> bool:
    """The GPU row answers with at least the §14 residency VRAM gate."""
    gpu = measured.get("hardware", {}).get("gpu")
    vram = gpu.get("vram_bytes") if isinstance(gpu, dict) else None
    return isinstance(vram, int) and vram >= VRAM_GATE_BYTES
