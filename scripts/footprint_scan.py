#!/usr/bin/env python3
"""File-scan mechanics for the footprint probe (design F0).

The design's scan set: the leg's working folder, the system temp
folder, the user home, and the drive root. Roots are scanned in order
and every resolved path is claimed once, so the leg's own scratch tree
(inside temp on Windows) is counted exactly one time. Depth caps keep
the home and drive-root walks bounded; the drive root gets depth 1,
because a full drive walk is not a measurement, it is a second career.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

MAX_SCAN_FILES = 400_000
IGNORE_DIR_NAMES = frozenset({"node_modules", ".git", "__pycache__"})


def _walk_root(root: Path, depth_cap: int, counter: list[int]) -> dict[str, int]:
    """One resolved path -> size map for a scan root, depth-capped."""
    found: dict[str, int] = {}
    base_depth = len(root.parts)
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in IGNORE_DIR_NAMES]
        if len(Path(current).parts) - base_depth >= depth_cap:
            dirs[:] = []
        for name in files:
            counter[0] += 1
            if counter[0] > MAX_SCAN_FILES:
                return found
            path = Path(current) / name
            try:
                found[str(path.resolve())] = path.stat().st_size
            except OSError:
                continue
        if counter[0] > MAX_SCAN_FILES:
            return found
    return found


def snapshot_roots(roots: list[tuple[str, Path, int]]) -> dict[str, int]:
    """All scanned files as one resolved-path -> size map (no overlap)."""
    seen: dict[str, int] = {}
    counter = [0]
    for _label, root, depth in roots:
        if not root.exists():
            continue
        for path, size in _walk_root(root, depth, counter).items():
            if path not in seen:
                seen[path] = size
    return seen


def snapshot_diff(before: dict[str, int], after: dict[str, int]) -> tuple[int, int]:
    """(new file count, bytes added) between two snapshots."""
    added = [p for p in after if p not in before]
    grown = sum(
        max(0, size - before[path])
        for path, size in after.items()
        if path in before and size > before[path]
    )
    return len(added), sum(after[p] for p in added) + grown


def paths_in(prefix: str, added: list[str]) -> int:
    """Byte total for added paths under one resolved prefix."""
    return sum(
        _size_of(p) for p in added if p.startswith(prefix)
    )


def _size_of(path_str: str) -> int:
    try:
        return Path(path_str).stat().st_size
    except OSError:
        return 0


def scan_roots_for(leg_dir: Path, home: Path) -> list[tuple[str, Path, int]]:
    """The design's scan set: working folder, temp, home, drive root.

    `home` is the leg's redirected user profile (a fresh machine's
    home), not the probe user's real one — the measurement stays the
    bare-machine truth and the real profile is never touched.
    """
    roots: list[tuple[str, Path, int]] = [
        ("work", leg_dir, 24),
        ("temp", Path(tempfile.gettempdir()), 8),
    ]
    if sys.platform != "win32":
        roots.append(("temp", Path("/tmp"), 8))
    roots.append(("home", home, 8))
    roots.append(("drive", Path(home.anchor), 1))
    return roots


def model_bytes(home: Path) -> int:
    """Bytes currently under the model dirs (Ollama blobs + HF cache)."""
    total = 0
    for root in model_dir_paths(home):
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.is_file():
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
    return total


def dir_bytes(root: Path) -> int:
    """Total file bytes under one directory (0 when absent)."""
    if not root.exists():
        return 0
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def model_dir_paths(home: Path) -> list[Path]:
    """The dirs 'model bytes' counts: Ollama blobs + HF weight cache."""
    paths = [home / ".ollama", home / ".cache" / "huggingface"]
    if sys.platform == "win32":
        paths.append(home / "AppData" / "Local" / "huggingface")
    return paths


def weight_cache_dir(home: Path) -> Path:
    """huggingface_hub's default snapshot cache root."""
    return home / ".cache" / "huggingface" / "hub"


def duckdb_extension_dir(home: Path) -> Path:
    """DuckDB's default per-user extension install dir."""
    return home / ".duckdb" / "extensions"


__all__ = [
    "MAX_SCAN_FILES",
    "dir_bytes",
    "duckdb_extension_dir",
    "model_bytes",
    "model_dir_paths",
    "paths_in",
    "scan_roots_for",
    "snapshot_diff",
    "snapshot_roots",
    "weight_cache_dir",
]
