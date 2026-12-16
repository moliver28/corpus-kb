"""Instruction-set row of the install probe.

ISA comes from feature APIs, never from a CPU-name string (design §4).
numpy's CPUID-based feature dict is the truth source; Windows' own
``IsProcessorFeaturePresent`` answers are recorded as a cross-check
only. On hybrid silicon the OS API reports the mask of the answering
core, not the usable set, so it never drives a binding.
"""

from __future__ import annotations

import ctypes
import platform
import sys
from typing import Any

from corpus_kb._setup.probe.writers import skip

#: The probe's ISA keys mapped to the numpy feature names.
ISA_KEYS: dict[str, str] = {
    "avx2": "AVX2",
    "avx512_f": "AVX512F",
    "f16c": "F16C",
    "fma3": "FMA3",
    "avx512_vnni": "AVX512VNNI",
    "neon": "NEON",
    "sse4_2": "SSE42",
    "bmi2": "BMI2",
}

# IsProcessorFeaturePresent ids (winnt.h): AVX 36, AVX2 41, AVX-512F 42.
_WIN_FEATURE_IDS: dict[str, int] = {"avx": 36, "avx2": 41, "avx512_f": 42}


def isa_row() -> dict[str, Any]:
    """Instruction-set row: numpy CPUID truth, OS feature API cross-check."""
    row: dict[str, Any] = {
        "arch": {
            "AMD64": "x86_64",
            "x86_64": "x86_64",
            "arm64": "aarch64",
            "AARCH64": "aarch64",
        }.get(platform.machine(), platform.machine()),
        "source": None,
    }
    row.update(dict.fromkeys(ISA_KEYS, None))
    try:
        import importlib

        module = importlib.import_module("numpy._core._multiarray_umath")
        features = getattr(module, "__cpu_features__", None)
        if isinstance(features, dict):
            for key, numpy_name in ISA_KEYS.items():
                row[key] = bool(features.get(numpy_name, False))
            row["source"] = "numpy-cpuid"
    except (ImportError, AttributeError):
        row["source"] = None
    return row


def os_feature_cross_check() -> dict[str, Any]:
    """Windows feature-API answers, recorded as a cross-check row."""
    if sys.platform != "win32":
        return skip("The OS feature cross-check is Windows-only.")
    return {
        "avx": bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(36)),
        "avx2": bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(41)),
        "avx512_f": bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(42)),
        "source": "IsProcessorFeaturePresent",
    }
