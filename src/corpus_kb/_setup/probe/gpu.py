"""GPU rows of the install probe: the nvidia-smi fact row, the memory
model, and the in-process model runtime verdict (issue #787).

Every row degrades to an honest skip record when its source is absent.
The runtime verdict is presence-based (fixed order: metal / cuda /
vulkan / cpu; D1/D2), so two runs on one machine agree byte for byte.
"""

from __future__ import annotations

import platform
import shutil
import sys
from typing import Any

from corpus_kb._setup.probe.hardware import _run
from corpus_kb._setup.probe.writers import skip


def gpu_row() -> dict[str, Any]:
    """GPU model and VRAM from nvidia-smi; an honest skip when absent."""
    smi = shutil.which("nvidia-smi")
    if smi is None:
        return skip("The nvidia-smi tool is not on PATH.")
    out = _run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    if out is None:
        return skip("nvidia-smi ran but gave no usable answer.")
    gpus = []
    total_bytes = 0
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2 or not parts[1].isdigit():
            continue
        gpus.append(parts[0])
        total_bytes += int(parts[1]) * 1024 * 1024
    if not gpus:
        return skip("nvidia-smi listed no GPU with a memory size.")
    return {
        "models": gpus,
        "vram_bytes": total_bytes,
        "memory_model": "discrete",
        "source": "nvidia-smi",
    }


def model_runtime_row(gpu: dict[str, Any]) -> dict[str, Any]:
    """The in-process model runtime verdict (issue #787; D1/D2).

    Fixed candidate order: metal (darwin arm64), cuda (the nvidia-smi
    GPU row answered), vulkan (vulkaninfo answers), then cpu. The first
    present backend wins and the row records the reason. Presence
    checks only — no clock, no network — so two runs on one machine
    agree byte for byte (D8).
    """
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return {"verdict": "metal", "reason": "darwin arm64", "source": "platform"}
    models = gpu.get("models")
    if isinstance(models, list) and models:
        names = ",".join(str(name) for name in models)
        return {
            "verdict": "cuda",
            "reason": f"nvidia-smi listed {names}",
            "source": "nvidia-smi",
        }
    info = shutil.which("vulkaninfo")
    if info is not None:
        out = _run([info, "--summary"])
        if out and "GPU" in out:
            return {
                "verdict": "vulkan",
                "reason": "vulkaninfo listed a GPU",
                "source": "vulkaninfo",
            }
    return {
        "verdict": "cpu",
        "reason": "no accelerated backend present",
        "source": "probe",
    }


def memory_model_row(gpu: dict[str, Any]) -> str | None:
    """Unified (Apple silicon) vs discrete memory model, or None."""
    if sys.platform == "darwin" and platform.machine() in ("arm64", "aarch64"):
        return "unified"
    if not isinstance(gpu, dict) or gpu.get("status") == "skipped":
        return None
    return str(gpu.get("memory_model")) or None
