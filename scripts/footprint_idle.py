#!/usr/bin/env python3
"""The IDLE leg of the footprint probe (design F0).

Install and setup run as ungated bootstraps, the server starts, then
60 seconds of silence. The reserved `server_info` identity reports the
gateway read counter before and after; the delta and the tree's
resident RAM are the gated rows.
"""

from __future__ import annotations

import json

import time
from pathlib import Path

import footprint_lib as flib
import footprint_server as fsrv
from footprint_legs import (
    INSTALL_EXTRAS,
    LegContext,
    install_wheel_stage,
    run_leg_stage,
    start_server_stage,
    stop_stale_server,
    windows_magic_fixup,
)
from footprint_proxy import RecordingProxy, spawn_proxy


IDLE_SECONDS = 60


def idle_leg(scratch: Path, port: int, wheel: Path) -> LegContext:
    """The IDLE leg: bootstraps, start, 60 s silence, read counter."""
    ctx = LegContext("idle", scratch, port + 2)
    fsrv.write_leg_config(
        ctx.work_dir, ctx.port, ctx.work_dir / "corpus.duckdb", stub_port=None
    )
    proxy, _thread = spawn_proxy(
        set(flib.PIP_INSTALL_INDEX_HOSTS), str(ctx.leg_dir / "proxy.log")
    )
    proxy_url = f"http://127.0.0.1:{proxy.port}"
    try:
        _idle_stages(ctx, wheel, proxy, proxy_url)
    finally:
        stop_stale_server(ctx)
        try:
            ctx.report["proxy_hosts"] = proxy.recorder.seen
            (ctx.leg_dir / "footprint-report-partial.json").write_text(
                json.dumps(ctx.report, indent=2, default=str), encoding="utf-8"
            )
        except Exception:
            pass
        proxy.shutdown()

    return ctx


def _idle_stages(
    ctx: LegContext, wheel: Path, proxy: RecordingProxy, proxy_url: str
) -> None:
    """Bootstrap install + setup, then the gated silence window."""
    install_wheel_stage(ctx, wheel, INSTALL_EXTRAS, proxy_url)
    windows_magic_fixup(ctx)
    proxy.recorder.add_allowed(flib.DUCKDB_EXTENSION_HOST)
    setup_cmd = [str(flib.venv_corpus_kb(ctx.venv_dir)), "setup", "--backend", "duckdb"]
    run, _monitor = run_leg_stage(ctx, "setup", setup_cmd, proxy_url, confirm_stdin=True)
    if run.exit_code != 0:
        raise SystemExit(f"IDLE setup stage failed:\n{run.stderr_tail}")
    ctx.note("install + setup are ungated bootstraps on the IDLE leg")
    from footprint_legs import start_server_stage

    start_server_stage(ctx, ui_open_zero=True)
    time.sleep(3.0)
    before = fsrv.read_identity(ctx.config_path, ctx.home_dir)
    after_reads = _read_after_silence(ctx, before)
    rss = flib.tree_rss_bytes(flib.children_pids(ctx.server_pid))
    ctx.row("idle_sql_reads_delta_max", after_reads)
    ctx.row("idle_tree_rss_bytes_max", rss)
    ctx.report["idle_reads"] = {
        "before": (before or {}).get("read_counter"),
        "after": (before or {}).get("read_counter", 0) + after_reads,
    }


def _read_after_silence(ctx: LegContext, before: dict[str, object] | None) -> int:
    """Sleep the idle window, then the counter delta vs `before`."""
    start = int((before or {}).get("read_counter", 0))
    time.sleep(IDLE_SECONDS)
    after = fsrv.read_identity(ctx.config_path, ctx.home_dir)
    if after is None:
        raise SystemExit("IDLE leg server stopped answering during the idle window")
    end = int(after.get("read_counter", 0))
    return max(0, end - start)


__all__ = ["IDLE_SECONDS", "idle_leg"]

__all__ = ["IDLE_SECONDS", "idle_leg"]

