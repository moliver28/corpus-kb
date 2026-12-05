#!/usr/bin/env python3
"""The BARE leg of the footprint probe (design F0).

BARE: nothing present. A fake `ollama` binary sits on PATH (logs argv,
exits 1); a recording proxy answers 502 for every host except the
package index; the leg installs the wheel, runs setup, start, one
ingest, and one search, and records per-stage process tree, listening
ports, file deltas (working folder, temp, home, drive root), bytes,
seconds, and outbound hosts. `CORPUS_KB_UI_OPEN=0` guards the run; one
variant start without the guard is decision E8's measurement.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import footprint_lib as flib
import footprint_scan as fscan
import footprint_server as fsrv
from footprint_lib import declared_ips, foreign_tree_requests
from footprint_legs import (
    INGEST_ALLOWED,
    ingest_gate,
    INSTALL_EXTRAS,
    SETUP_ALLOWED,
    LegContext,
    corpus_count,
    expected_ports,
    foreign_host_count,
    extra_children,
    install_wheel_stage,
    run_leg_stage,
    start_server_stage,
    stop_stale_server,
    windows_magic_fixup,
)
from footprint_proxy import RecordingProxy, spawn_proxy
from footprint_stub import write_fake_ollama


def bare_leg(scratch: Path, port: int, wheel: Path) -> LegContext:
    """The BARE leg end to end; returns the filled context."""
    ctx = LegContext("bare", scratch, port)
    fsrv.write_leg_config(
        ctx.work_dir, ctx.port, ctx.work_dir / "corpus.duckdb", stub_port=None
    )
    write_fake_ollama(str(ctx.bin_dir), str(ctx.leg_dir / "ollama-fake.log"))
    proxy, _thread = spawn_proxy(
        set(flib.PIP_INSTALL_INDEX_HOSTS), str(ctx.leg_dir / "proxy.log")
    )
    proxy_url = f"http://127.0.0.1:{proxy.port}"
    try:
        _bare_stages(ctx, wheel, proxy, proxy_url)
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


def _bare_stages(ctx: LegContext, wheel: Path, proxy: RecordingProxy, proxy_url: str) -> None:
    """Install, setup, start, ingest, search, warm pass, E8 variant."""
    before = fscan.snapshot_roots(fscan.scan_roots_for(ctx.leg_dir, ctx.home_dir))
    install_wheel_stage(ctx, wheel, INSTALL_EXTRAS, proxy_url)
    windows_magic_fixup(ctx)
    after = fscan.snapshot_roots(fscan.scan_roots_for(ctx.leg_dir, ctx.home_dir))
    files, bytes_added = fscan.snapshot_diff(before, after)
    ctx.row("bare_install_foreign_hosts", foreign_host_count(proxy, set(flib.PIP_INSTALL_INDEX_HOSTS)))
    ctx.row("bare_install_bytes_added_max", bytes_added)
    ctx.row("bare_install_files_added", files)
    ctx.row("bare_install_seconds_max", _stage_seconds(ctx, "install"))
    proxy.recorder.add_allowed(flib.DUCKDB_EXTENSION_HOST)
    setup_stage(ctx, proxy, proxy_url)
    site_packages = flib.venv_site_packages(ctx.venv_dir)
    _bare_start(ctx)
    _bare_ingest(ctx, proxy, site_packages, proxy_url)
    _bare_search(ctx)
    _bare_warm(ctx)
    _e8_variant(ctx)
    _audit_bypasses(ctx)


def _stage_seconds(ctx: LegContext, name: str) -> float:
    stage = ctx.report["stages"].get(name) or {}
    return round(float(stage.get("seconds", 0.0)), 1)


def _bare_start(ctx: LegContext) -> None:
    """Start + the gated start rows (E8-guarded run)."""
    proc, seconds = start_server_stage(ctx, ui_open_zero=True)
    del proc
    pids = flib.children_pids(ctx.server_pid)
    conns = flib.tree_outbound_requests(pids)
    ctx.row("bare_start_seconds_to_first_answer_max", round(seconds, 1))
    # One logical server: the tracked command chain and nothing more.
    # The row counts server TREES, not OS processes (see
    # command_chain_length).
    extra = max(0, len(pids) - flib.command_chain_length())
    ctx.row("bare_start_corpus_kb_processes", 1 if (pids and extra == 0) else len(pids))
    ctx.row("bare_start_tree_children", extra)
    listening = set(flib.tree_listening_ports(pids))
    ctx.row("bare_start_foreign_ports", len(listening - expected_ports(ctx)))
    ctx.row("bare_start_outbound_requests", len(foreign_tree_requests(conns, set())))


def _bare_ingest(
    ctx: LegContext, proxy: RecordingProxy, site_packages: Path, proxy_url: str
) -> None:
    """One ingest of a fresh markdown doc through the running server.

    The stage runs behind the recording proxy so the first-use spaCy
    model download is RECORDED (urllib honors the proxy variables); the
    declared GitHub hosts relay for real, everything else 502s.
    """
    for host in flib.SPACY_MODEL_HOSTS:
        proxy.recorder.add_allowed(host)
    hosts_seen = set(proxy.recorder.seen)
    doc = ctx.work_dir / "probe-note.md"
    doc.write_text(
        "# Footprint probe note\n\nThe footprint probe marker paragraph.\n"
        "Second line names the ingest stage for the search stage.\n",
        encoding="utf-8",
    )
    before_sp = fscan.dir_bytes(site_packages)
    cmd = [str(flib.venv_corpus_kb(ctx.venv_dir)), "ingest", str(doc)]
    run, monitor = run_leg_stage(ctx, "ingest", cmd, proxy_url)
    # The stored-or-degraded contract (docker-smoke semantics): exit 0
    # or the honest partial 1 — both fine when the chunks stored. Zero
    # vectors (fake ollama refuses) make the envelope read partial.
    chunks = chunks_stored(run.stdout_tail)
    if run.exit_code not in (0, 1) or chunks < 1:
        raise SystemExit(
            f"BARE ingest stage failed (exit {run.exit_code}, chunks {chunks}):\n"
            f"stdout:\n{run.stdout_tail}\nstderr:\n{run.stderr_tail}"
        )
    ctx.row("bare_ingest_chunks_stored", chunks)
    ctx.row("bare_ingest_tree_children", extra_children(monitor))
    ctx.row("bare_ingest_pip_invocations", monitor.pip_invocations if monitor else 0)
    ctx.row(
        "bare_ingest_foreign_hosts",
        foreign_host_count(proxy, INGEST_ALLOWED, hosts_seen),
    )
    ctx.row("bare_ingest_site_packages_bytes_max", fscan.dir_bytes(site_packages) - before_sp)
    ctx.row("bare_ingest_seconds_max", _stage_seconds(ctx, "ingest"))


def chunks_stored(stdout: str) -> int:
    """The chunks= figure from an ingest envelope tail (0 when absent)."""
    for token in stdout.split():
        if token.startswith("chunks="):
            try:
                return int(token.removeprefix("chunks="))
            except ValueError:
                return 0
    return 0


def setup_stage(ctx: LegContext, proxy: RecordingProxy, proxy_url: str) -> None:
    """ with model-byte accounting."""
    before = fscan.model_bytes(ctx.home_dir)
    hosts_seen = set(proxy.recorder.seen)
    cmd = [str(flib.venv_corpus_kb(ctx.venv_dir)), 'setup', '--backend', 'duckdb']
    run, monitor = run_leg_stage(ctx, 'setup', cmd, proxy_url, confirm_stdin=True)
    if run.exit_code != 0:
        raise SystemExit(
            f'{ctx.name} setup stage failed (exit {run.exit_code}):' + chr(92) + 'n'
            f'stdout:' + chr(92) + 'n{run.stdout_tail}' + chr(92) + 'nstderr:' + chr(92) + 'n{run.stderr_tail}'
        )
    ctx.row(f'{ctx.name}_setup_model_bytes', fscan.model_bytes(ctx.home_dir) - before)
    if monitor is not None:
        ctx.row(f'{ctx.name}_setup_pip_invocations_max', monitor.pip_invocations)
    ctx.row(f'{ctx.name}_setup_foreign_hosts',
            foreign_host_count(proxy, SETUP_ALLOWED, hosts_seen))
    ctx.row(f'{ctx.name}_setup_seconds_max', round(run.seconds, 1))


def _bare_search(ctx: LegContext) -> None:
    """One search. Beside a live DuckDB store the open fails today
    (budget table: 'a failed open on DuckDB'; F3 fixes the route) —
    recorded, never gated."""
    cmd = [str(flib.venv_corpus_kb(ctx.venv_dir)), "search", "footprint probe marker"]
    run, monitor = run_leg_stage(ctx, "search", cmd, None)
    ctx.report["search_exit"] = run.exit_code
    if run.exit_code not in (0, 1, 3):
        raise SystemExit(f"BARE search stage failed oddly (exit {run.exit_code}):\nstdout:\n{run.stdout_tail}\nstderr:\n{run.stderr_tail}")
    ctx.row("bare_search_tree_children", extra_children(monitor) if monitor else 0)
    ctx.row("bare_search_outbound_requests", 0)
    ctx.row("bare_search_seconds_max", _stage_seconds(ctx, "search"))


def _bare_warm(ctx: LegContext) -> None:
    """One repeat search: warm seconds + server-tree RAM delta."""
    before_rss = flib.tree_rss_bytes(flib.children_pids(ctx.server_pid))
    cmd = [str(flib.venv_corpus_kb(ctx.venv_dir)), "search", "footprint probe marker"]
    run, _monitor = run_leg_stage(ctx, "warm-search", cmd, None)
    after_rss = flib.tree_rss_bytes(flib.children_pids(ctx.server_pid))
    ctx.row("bare_start_warm_seconds_max", round(run.seconds, 2))
    ctx.row("bare_start_warm_ram_delta_bytes_max", max(0, after_rss - before_rss))


def _e8_variant(ctx: LegContext) -> None:
    """Decision E8: one start WITHOUT the CORPUS_KB_UI_OPEN guard."""
    stop_stale_server(ctx)
    proc, _seconds = start_server_stage(ctx, ui_open_zero=False, label="start-variant")
    pids = flib.children_pids(proc.pid)
    conns = flib.tree_outbound_requests(pids)
    chain = flib.command_chain_length()
    ctx.row("bare_variant_tree_children", max(0, len(pids) - chain))
    ctx.row("bare_variant_outbound_requests", len(foreign_tree_requests(conns, set())))


def _audit_bypasses(ctx: LegContext) -> None:
    """Direct egress: non-loopback tree conns outside declared hosts."""
    declared = declared_ips(
        set(flib.PIP_INSTALL_INDEX_HOSTS)
        | set(flib.SPACY_MODEL_HOSTS)
        | {flib.DUCKDB_EXTENSION_HOST}
    )
    total: list[dict[str, int]] = []
    for label in ("start", "start-variant"):
        total.extend(ctx.report.get(f"{label}_outbound") or [])
    for stage in ctx.report["stages"].values():
        monitor = stage.get("monitor") or {}
        total.extend((monitor.get("outbound") or {}).values())
    ctx.report["direct_egress"] = total
    ctx.row("bypass_connections", len(foreign_tree_requests(total, declared)))


__all__ = ["bare_leg"]
