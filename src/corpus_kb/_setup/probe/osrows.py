"""OS rows of the install probe: page size, large/huge pages, loopback.

The loopback refusal timings measured here are the same numbers the
degraded embed-refusal row needs (a dead daemon is a dead loopback
port), so they are measured once and reported in both rows.
"""

from __future__ import annotations

import ctypes
import mmap
import platform
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from corpus_kb._setup.probe.writers import MS_BAND_EDGES, skip, stable_band

#: How long a refusal probe may wait before the port is judged filtered.
_REFUSAL_TIMEOUT_S = 5.0

#: The constant dead port for refusal probes (never a just-closed port).
#: tcpmux/1 carries no service on dev boxes or CI runners.
_DEAD_PORT = 1


def os_row() -> dict[str, Any]:
    """OS identity and the base page size (``mmap.PAGESIZE``)."""
    page = getattr(mmap, "PAGESIZE", None)
    return {
        "system": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "page_size_bytes": int(page) if page else None,
        "page_source": "mmap.PAGESIZE",
    }


def large_pages_row() -> dict[str, Any]:
    """Windows large-page privilege state from ``whoami /priv``."""
    if sys.platform != "win32":
        return skip("Large-page privilege is a Windows row.")
    whoami = "C:/Windows/System32/whoami.exe"
    try:
        out = subprocess.run(
            [whoami, "/priv", "/fo", "list"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired, AttributeError):
        return skip("The privilege list did not run; state unknown.")
    state = "absent"
    for line in out.splitlines():
        if "SeLockMemoryPrivilege" in line:
            state = "enabled" if " Enabled" in line else "disabled"
            break
    return {"state": state, "source": "whoami-priv"}


def huge_pages_row() -> dict[str, Any]:
    """Linux huge pages: meminfo counters plus a MAP_HUGETLB self-test."""
    if sys.platform != "linux":
        return skip("Huge pages are a Linux row (macOS closes the lane).")
    counters: dict[str, int] = {}
    try:
        meminfo = Path("/proc/meminfo").read_text(encoding="ascii", errors="replace")
        for line in meminfo.splitlines():
            for key in ("HugePages_Total", "HugePages_Rsvd", "HugePageSize"):
                if line.startswith(key):
                    counters[key] = int(line.split()[1])
    except OSError:
        return skip("/proc/meminfo is not readable.")
    mmap_ok = _map_hugetlb_selftest()
    return {
        "huge_pages_total": counters.get("HugePages_Total"),
        "huge_pages_rsvd": counters.get("HugePages_Rsvd"),
        "huge_page_size_bytes": counters.get("HugePageSize"),
        "map_hugetlb_selftest": mmap_ok,
        "source": "proc-meminfo+ctypes-selftest",
    }


def _map_hugetlb_selftest() -> bool | None:
    """Try a MAP_HUGETLB anonymous mapping via ctypes; None when unsure."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        return None
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_long,
    ]
    addr = libc.mmap(
        None,
        4 * 1024 * 1024,
        0x0003,  # PROT_READ | PROT_WRITE
        0x40000 | 0x20 | 0x02,  # MAP_HUGETLB | MAP_ANONYMOUS | MAP_PRIVATE
        -1,
        0,
    )
    if addr in (None, ctypes.c_void_p(-1).value):
        return False
    libc.munmap(addr, 4 * 1024 * 1024)
    return True


def loopback_row() -> dict[str, Any]:
    """Which loopback answers first, and the dead-port refusal walls."""
    family = None
    try:
        infos = socket.getaddrinfo("localhost", 80, type=socket.SOCK_STREAM)
        for info in infos:
            if info[0] in (socket.AF_INET, socket.AF_INET6):
                family = "AF_INET6" if info[0] == socket.AF_INET6 else "AF_INET"
                break
    except socket.gaierror:
        family = None
    ipv4_ms = _refusal_samples_ms("127.0.0.1", socket.AF_INET)
    ipv6_ms = _refusal_samples_ms("::1", socket.AF_INET6)
    row: dict[str, Any] = {
        "first_family": family,
        "source": "dead-port-connect",
    }
    row["refusal_ipv4_ms_band"] = (
        stable_band(ipv4_ms, MS_BAND_EDGES)
        if ipv4_ms is not None
        else skip("The IPv4 refusal timed out.")
    )
    row["refusal_ipv6_ms_band"] = (
        stable_band(ipv6_ms, MS_BAND_EDGES)
        if ipv6_ms is not None
        else skip("The IPv6 refusal timed out.")
    )
    return row


def _refusal_samples_ms(host: str, family: int) -> list[float] | None:
    """Sorted connect-refusal times over three attempts on a dead port.

    The port is a constant, never a just-closed listener: a freshly
    closed port sometimes answers an instant RST on Windows, which
    would make the row flip between runs.
    """
    times: list[float] = []
    for _ in range(3):
        one = _one_refusal_ms(host, family)
        if one is None:
            return None  # A live listener answered; the wall is not there.
        times.append(one)
    times.sort()
    return times


def _one_refusal_ms(host: str, family: int) -> float | None:
    """One timed connect to the dead port; None when it connects."""
    try:
        sock = socket.socket(family=family, type=socket.SOCK_STREAM)
        sock.settimeout(_REFUSAL_TIMEOUT_S)
        started = time.perf_counter()
        try:
            sock.connect((host, _DEAD_PORT))
            return None  # A live listener answered; no refusal to time.
        except OSError:
            return (time.perf_counter() - started) * 1000.0
        finally:
            sock.close()
    except OSError:
        return None


#: Bands wider than the refusal walls keep the rows deterministic.
assert MS_BAND_EDGES[0] > 1.0
