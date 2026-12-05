#!/usr/bin/env python3
"""The PRESENT leg of the footprint probe (design F0).

A stub Ollama answers /api/tags and /api/embed; the fake `ollama`
binary is the pull counter (its log must hold no `pull`); the weight
cache is pre-filled (marker dirs + the spaCy model the leg's own
unstructured pins — the real rows land with F1); a conflict-free
extra set ([duckdb,ui,semchunk]; [docling] and [semchunk] cannot
share one env) is installed. The same stages must record 0 pulls /
0 installs / 0 downloads; the DuckDB extension cache is bootstrapped
first so `INSTALL fts` stays a cache hit, not a download."""

from __future__ import annotations

import json
import threading

from pathlib import Path

import footprint_lib as flib
import footprint_scan as fscan
import footprint_server as fsrv
from footprint_legs import (
    SETUP_ALLOWED,
    LegContext,
    extra_children,
    foreign_host_count,
    install_wheel_stage,
    run_leg_stage,
    start_server_stage,
    stop_stale_server,
    windows_magic_fixup,
)
from footprint_proxy import RecordingProxy, spawn_proxy
from footprint_stub import OllamaStub, write_fake_ollama

PRESENT_EXTRAS = "duckdb,ui,semchunk"
WEIGHT_MARKERS = ("fastino/gliner2-large-v1", "knowledgator/gliner-relex-large-v1.0")


def present_leg(scratch: Path, port: int, wheel: Path) -> LegContext:
    """The PRESENT leg end to end; returns the filled context."""
    ctx = LegContext("present", scratch, port + 1)
    log = str(ctx.leg_dir / "ollama-stub.log")
    stub = OllamaStub(log, fsrv.DEFAULT_EMBED_MODEL, fsrv.DEFAULT_EMBED_DIMS)
    # The stub must SERVE, or /api/embed hangs to the embed timeout
    # and shutdown() waits on an event only serve_forever would set.
    threading.Thread(target=stub.serve, name="ollama-stub", daemon=True).start()
    fsrv.write_leg_config(
        ctx.work_dir, ctx.port, ctx.work_dir / "corpus.duckdb", stub_port=stub.port
    )
    write_fake_ollama(str(ctx.bin_dir), str(ctx.leg_dir / "ollama-fake.log"))
    proxy, _thread = spawn_proxy(
        set(flib.PIP_INSTALL_INDEX_HOSTS), str(ctx.leg_dir / "proxy.log")
    )
    proxy_url = f"http://127.0.0.1:{proxy.port}"
    try:
        _present_stages(ctx, wheel, proxy, proxy_url)
    finally:
        stop_stale_server(ctx)
        stub.shutdown()
        try:
            ctx.report["proxy_hosts"] = proxy.recorder.seen
            (ctx.leg_dir / "footprint-report-partial.json").write_text(
                json.dumps(ctx.report, indent=2, default=str), encoding="utf-8"
            )
        except Exception:
            pass
        proxy.shutdown()

    return ctx


def _present_stages(ctx: LegContext, wheel: Path, proxy: RecordingProxy, proxy_url: str) -> None:
    """Bootstrap, then the gated PRESENT window over the same stages."""
    from footprint_legs import start_server_stage

    flib.create_venv(ctx.venv_dir)
    install_wheel_stage(ctx, wheel, PRESENT_EXTRAS, proxy_url)
    windows_magic_fixup(ctx)
    _bootstrap_caches(ctx)
    before_downloads = _download_surface_bytes(ctx.home_dir)
    before_sp_files = _sp_file_count(ctx.venv_dir)
    proxy.recorder.add_allowed(flib.DUCKDB_EXTENSION_HOST)
    _present_setup(ctx, proxy, proxy_url)
    start_server_stage(ctx, ui_open_zero=True)
    _present_ingest(ctx)
    _present_search(ctx)
    ctx.row("present_pulls", _pull_count(ctx))
    ctx.row("present_installs", _sp_file_count(ctx.venv_dir) - before_sp_files)
    ctx.row("present_downloads", _download_surface_bytes(ctx.home_dir) - before_downloads)
    ctx.row("present_foreign_hosts", foreign_host_count(proxy, SETUP_ALLOWED))


def _bootstrap_caches(ctx: LegContext) -> None:
    """Pre-leg cache fills, recorded as bootstrap (not gated stages):
    the DuckDB extension cache, the weight-cache markers, and the spaCy
    model the first partition would otherwise download (the design's
    'weight cache is pre-filled', applied to the section-5 row)."""
    cmd = [
        str(flib.venv_python(ctx.venv_dir)),
        "-c",
        "import duckdb; con = duckdb.connect(':memory:'); "
        "con.execute('INSTALL fts'); con.execute('LOAD fts'); "
        "con.execute('INSTALL vss'); con.execute('LOAD vss')",
    ]
    run, _monitor = run_leg_stage(ctx, "bootstrap-caches", cmd, None)
    ctx.note(f"extension bootstrap exit {run.exit_code} (declared bootstrap)")
    markers = _weight_cache_markers(ctx.home_dir)
    ctx.note(f"weight cache markers: {', '.join(markers)}")
    ctx.note(f"spaCy pre-fill exit {_prefill_spacy_model(ctx)} (declared bootstrap)")


def _weight_cache_markers(home: Path) -> list[str]:
    """Create the marker snapshot dirs; returns the created names."""
    hub = fscan.weight_cache_dir(home)
    made = []
    for weight_id in WEIGHT_MARKERS:
        marker = hub / ("models--" + weight_id.replace("/", "--"))
        marker.mkdir(parents=True, exist_ok=True)
        made.append(marker.name)
    return made


def _prefill_spacy_model(ctx: LegContext) -> int:
    """Pre-install the spaCy model the leg's own unstructured pins,
    into the leg venv, before the gate window opens."""
    probe = [str(flib.venv_python(ctx.venv_dir)), "-c",
             "from unstructured.nlp.tokenize import _SPACY_MODEL_URL as u; print(u)"]
    run, _monitor = run_leg_stage(ctx, "spacy-url", probe, None)
    url = run.stdout_tail.strip().splitlines()[-1] if run.stdout_tail else ""
    if not url.startswith("http"):
        return 1
    import urllib.request
    from urllib.parse import urlsplit

    wheel = ctx.leg_dir / Path(urlsplit(url).path).name
    urllib.request.urlretrieve(url, wheel)
    cmd = [
        str(flib.venv_python(ctx.venv_dir)),
        "-m",
        "pip",
        "install",
        "--no-index",
        str(wheel),
    ]
    done, _monitor = run_leg_stage(ctx, "spacy-prefill", cmd, None)
    return done.exit_code


def fscan_weight_cache_markers() -> list[str]:
    """Create the marker snapshot dirs; returns the created names."""
    hub = fscan.weight_cache_dir(ctx.home_dir)
    made: list[str] = []
    for weight_id in WEIGHT_MARKERS:
        marker = hub / ("models--" + weight_id.replace("/", "--"))
        marker.mkdir(parents=True, exist_ok=True)
        made.append(marker.name)
    return made


def _download_surface_bytes(home: Path) -> int:
    """Bytes under the download surfaces the 0-gate watches: the HF
    weight cache, the DuckDB extension dir, the Ollama blobs."""
    roots = [fscan.weight_cache_dir(home).parent, fscan.duckdb_extension_dir(home)]
    roots.extend(fscan.model_dir_paths(home))
    total = 0
    seen: set[str] = set()
    for root in roots:
        if not root.exists():
            continue
        resolved = str(root.resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        total += _tree_bytes(root, seen)
    return total


def _tree_bytes(root: Path, seen: set[str]) -> int:
    total = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            total += path.stat().st_size
        except OSError:
            continue
    return total


def _sp_file_count(venv_dir: Path) -> int:
    """File count under the venv's site-packages (the installs gate)."""
    site = flib.venv_site_packages(venv_dir)
    if not site.exists():
        return 0
    return sum(1 for path in site.rglob("*") if path.is_file())


def _pull_count(ctx: LegContext) -> int:
    """`pull` lines in the fake ollama log — the design's pull counter."""
    log = ctx.leg_dir / "ollama-fake.log"
    if not log.exists():
        return 0
    return sum(1 for line in log.read_text(encoding="utf-8").splitlines() if "pull" in line)


def _present_setup(ctx: LegContext, proxy: RecordingProxy, proxy_url: str) -> None:
    """Setup on the PRESENT path; pip invocation ceiling recorded too."""
    cmd = [str(flib.venv_corpus_kb(ctx.venv_dir)), "setup", "--backend", "duckdb"]
    before = fscan.model_bytes(ctx.home_dir)
    run, monitor = run_leg_stage(ctx, "setup", cmd, proxy_url, confirm_stdin=True)
    if run.exit_code != 0:
        raise SystemExit(f"PRESENT setup stage failed (exit {run.exit_code}):\nstdout:\n{run.stdout_tail}\nstderr:\n{run.stderr_tail}")
    ctx.row("present_setup_model_bytes", fscan.model_bytes(ctx.home_dir) - before)
    if monitor is not None:
        ctx.row("present_setup_pip_invocations_max", monitor.pip_invocations)
    ctx.row("present_setup_seconds_max", round(run.seconds, 1))


def _present_ingest(ctx: LegContext) -> None:
    """One ingest; embeddings come from the stub (real vectors)."""
    doc = ctx.work_dir / "probe-note.md"
    doc.write_text(
        "# Footprint probe note\n\nThe footprint probe marker paragraph.\n"
        "Second line names the ingest stage for the search stage.\n",
        encoding="utf-8",
    )
    cmd = [str(flib.venv_corpus_kb(ctx.venv_dir)), "ingest", str(doc)]
    run, _monitor = run_leg_stage(ctx, "ingest", cmd, None)
    if run.exit_code != 0:
        raise SystemExit(f"PRESENT ingest stage failed (exit {run.exit_code}):\nstdout:\n{run.stdout_tail}\nstderr:\n{run.stderr_tail}")
    ctx.row("present_ingest_seconds_max", round(run.seconds, 1))


def _present_search(ctx: LegContext) -> None:
    """One search beside the live server (failed open is today's truth)."""
    cmd = [str(flib.venv_corpus_kb(ctx.venv_dir)), "search", "footprint probe marker"]
    run, _monitor = run_leg_stage(ctx, "search", cmd, None)
    ctx.report["search_exit"] = run.exit_code
    if run.exit_code not in (0, 1, 3):
        raise SystemExit(f"PRESENT search stage failed oddly (exit {run.exit_code}):\nstdout:\n{run.stdout_tail}\nstderr:\n{run.stderr_tail}")
    ctx.row("present_search_seconds_max", round(run.seconds, 1))

__all__ = ["PRESENT_EXTRAS", "WEIGHT_MARKERS", "present_leg"]

