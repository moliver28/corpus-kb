"""Hardware rows of the install probe: ISA, cores, cache, memory, GPU.

Every row degrades to an honest skip record when its source is absent,
so the probe never fails on a machine missing a sensor. No CPU-name
string is ever parsed for a fact (design §4: nothing is read from a CPU
name); ISA comes from feature APIs only.
"""

from __future__ import annotations

import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from corpus_kb._setup.probe.writers import skip


def _run(command: list[str], timeout: float = 30.0) -> str | None:
    """Run a helper tool, return stdout; None when the tool is absent."""
    try:
        out = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def _powershell_cim() -> dict[str, Any] | None:
    """One CIM query for processor, physical memory, cache and RAM."""
    if sys.platform != "win32":
        return None
    script = (
        "Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,"
        "NumberOfLogicalProcessors,Architecture | ConvertTo-Json -Compress; "
        "'---'; Get-CimInstance Win32_PhysicalMemory | Select-Object DeviceLocator,"
        "Capacity,Speed,ConfiguredClockSpeed | ConvertTo-Json -Compress -Depth 3; "
        "'---'; Get-CimInstance Win32_CacheMemory | Select-Object Level,InstalledSize "
        "| ConvertTo-Json -Compress; '---'; Get-CimInstance Win32_ComputerSystem "
        "| Select-Object TotalPhysicalMemory | ConvertTo-Json -Compress"
    )
    out = _run(["powershell", "-NoProfile", "-Command", script])
    if out is None:
        return None
    sections = out.split("---")
    names = ("cpu", "dimms", "cache", "system")
    parsed: dict[str, Any] = {}
    for name, section in zip(names, sections, strict=False):
        try:
            parsed[name] = json.loads(section.strip() or "null")
        except json.JSONDecodeError:
            parsed[name] = None
    return parsed


def cores_row(cim: dict[str, Any] | None) -> dict[str, Any]:
    """Physical/logical core counts, read from firmware where it reports."""
    import os

    if cim and cim.get("cpu"):
        cpu = cim["cpu"][0] if isinstance(cim["cpu"], list) else cim["cpu"]
        return {
            "physical": int(cpu.get("NumberOfCores") or 0) or None,
            "logical": int(cpu.get("NumberOfLogicalProcessors") or 0) or None,
            "cpu_name": cpu.get("Name"),
            "source": "firmware-cim",
        }
    if sys.platform == "linux":
        flags_text = _read_text("/proc/cpuinfo")
        physical = None
        logical = 0
        if flags_text:
            for line in flags_text.splitlines():
                if line.startswith("processor"):
                    logical += 1
                if line.startswith("cpu cores") and physical is None:
                    physical = int(line.rsplit(":", 1)[-1])
        return {
            "physical": physical,
            "logical": logical or os.cpu_count(),
            "cpu_name": None,
            "source": "proc-cpuinfo",
        }
    if sys.platform == "darwin":
        out = _run(["sysctl", "-n", "hw.physicalcpu", "hw.logicalcpu"])
        if out:
            lines = out.split()
            return {
                "physical": int(lines[0]),
                "logical": int(lines[1]) if len(lines) > 1 else None,
                "cpu_name": None,
                "source": "sysctl",
            }
    return skip("No firmware core source on this OS.")


def cache_row(cim: dict[str, Any] | None) -> dict[str, Any]:
    """Per-level cache sizes where firmware reports them; honest skip else."""
    if cim and isinstance(cim.get("cache"), list):
        levels: dict[str, int] = {}
        for entry in cim["cache"]:
            level = int(entry.get("Level") or 0)
            size_kb = int(entry.get("InstalledSize") or 0)
            if level in (3, 4, 5) and size_kb:
                key = f"l{level - 2}_bytes"
                levels[key] = levels.get(key, 0) + size_kb * 1024
        if levels:
            return {**levels, "source": "firmware-cim"}
    if sys.platform == "linux":
        sizes: dict[str, int] = {}
        base = "/sys/devices/system/cpu/cpu0/cache"
        for index in ("index0", "index1", "index2", "index3"):
            level_text = _read_text(f"{base}/{index}/level")
            size_text = _read_text(f"{base}/{index}/size")
            if not level_text or not size_text:
                continue
            try:
                level = int(level_text)
            except ValueError:
                continue
            size = _size_to_bytes(size_text)
            if size is None:
                continue
            key = f"l{level}_bytes"
            sizes[key] = sizes.get(key, 0) + size
        if sizes:
            return {**sizes, "source": "sysfs-cache"}
    return skip("No firmware cache source on this OS.")


def memory_topology_row(cim: dict[str, Any] | None) -> dict[str, Any]:
    """DIMM slots, sizes and speeds where firmware reports them."""
    if cim and isinstance(cim.get("dimms"), list) and cim["dimms"]:
        modules = []
        for dimm in cim["dimms"]:
            capacity = int(dimm.get("Capacity") or 0)
            modules.append(
                {
                    "locator": dimm.get("DeviceLocator"),
                    "bytes": capacity or None,
                    "speed_mts": int(dimm.get("ConfiguredClockSpeed") or 0) or None,
                }
            )
        modules.sort(key=lambda m: str(m["locator"]))
        return {
            "modules": modules,
            "populated": len(modules),
            "source": "firmware-cim",
        }
    return skip("Firmware memory topology is not reported on this OS.")


def ram_bytes_row(cim: dict[str, Any] | None) -> dict[str, Any]:
    """Total physical RAM from firmware or the kernel."""
    if cim and cim.get("system") and cim["system"].get("TotalPhysicalMemory"):
        return {"bytes": int(cim["system"]["TotalPhysicalMemory"]), "source": "firmware-cim"}
    if sys.platform == "linux":
        text = _read_text("/proc/meminfo")
        if text:
            for line in text.splitlines():
                if line.startswith("MemTotal"):
                    kib = int(line.split()[1])
                    return {"bytes": kib * 1024, "source": "proc-meminfo"}
    if sys.platform == "darwin":
        out = _run(["sysctl", "-n", "hw.memsize"])
        if out:
            return {"bytes": int(out.strip()), "source": "sysctl"}
    return skip("No total-RAM source on this OS.")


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


def _read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _size_to_bytes(text: str) -> int | None:
    """Parse a sysfs size like '32K' into bytes. None when there is no number."""
    raw = text.strip().upper()
    multiplier = 1
    if raw.endswith(("K", "M", "G")):
        multiplier = {"K": 1024, "M": 1024**2, "G": 1024**3}[raw[-1]]
        raw = raw[:-1].strip()
    if not raw.isdigit():
        return None
    return int(raw) * multiplier


def memory_model_row(gpu: dict[str, Any]) -> str | None:
    """Unified (Apple silicon) vs discrete memory model, or None."""
    if sys.platform == "darwin" and platform.machine() in ("arm64", "aarch64"):
        return "unified"
    if not isinstance(gpu, dict) or gpu.get("status") == "skipped":
        return None
    return str(gpu.get("memory_model")) or None
