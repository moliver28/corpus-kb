"""The install probe: assemble the Wave 0 rows, write the artifacts.

``run_probe`` collects the plan's Wave 0 row set: the design §4 layered
rows and the §14 additions, minus the deferred Model-runtime and Disk
rows, plus the degraded rows and the degraded boot rows of the latency
plan. Machine facts go to
``machine.json``; timing rows go to ``machine_timings.json`` (never
byte-compared); the bindings evidence goes to ``kernel_bindings.json``.
Every row degrades to an honest skip record when its source is absent;
the probe never fails because a machine lacks a sensor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from corpus_kb._setup.probe import (
    bindings,
    blas,
    bootrows,
    hardware,
    isa,
    kernel_trial,
    model_trial,
    osrows,
    trials,
)
from corpus_kb._setup.probe import gpu as gpu_probe
from corpus_kb._setup.probe.writers import (
    BINDINGS_FILE,
    MACHINE_FILE,
    TIMINGS_FILE,
    fingerprint_id,
    write_canonical,
)

#: Location of the fixture store and output files when no directory is given.
DEFAULT_OUT_DIR = Path.home() / ".corpus-kb" / "probe"


@dataclass
class ProbeResult:
    """Outcome of one probe run: the payloads and where they went."""

    machine: dict[str, Any]
    timings: dict[str, Any]
    bindings: dict[str, Any]
    machine_path: Path
    timings_path: Path
    bindings_path: Path
    skips: list[str] = field(default_factory=list)
    console_note: str | None = None

    @property
    def skip_names(self) -> list[str]:
        """Dotted paths of the rows that recorded an honest skip."""
        return list(self.skips)


def run_probe(
    out_dir: Path | None = None,
    *,
    with_trials: bool = True,
    with_fixture_rows: bool = True,
    with_boot_rows: bool = False,
    trial_scale: str = "full",
    ollama_host: str | None = None,
    ollama_model: str | None = None,
) -> ProbeResult:
    """Run every probe row and write the three canonical artifacts.

    ``trial_scale`` shrinks the Wave 5 kernel trial for tests; only a
    full-scale run carries binding evidence (the resolver ignores the
    smoke scale by rule). ``ollama_host`` and ``ollama_model`` arm the
    model-runtime keep-alive trial; without them that row skips
    honestly and the lane keeps its shipped behavior.
    """
    target = Path(out_dir) if out_dir is not None else DEFAULT_OUT_DIR
    machine: dict[str, Any] = {"schema_version": 1}

    cim = hardware._powershell_cim()
    isa_row = isa.isa_row()
    isa_row["os_feature_api"] = isa.os_feature_cross_check()
    cores = hardware.cores_row(cim)
    cache = hardware.cache_row(cim)
    topology = hardware.memory_topology_row(cim)
    ram = hardware.ram_bytes_row(cim)
    gpu = gpu_probe.gpu_row()
    machine["hardware"] = {
        "isa": isa_row,
        "cores": cores,
        "cache": cache,
        "memory_topology": topology,
        "ram_bytes": ram,
        "gpu": gpu,
        "memory_model": gpu_probe.memory_model_row(gpu),
    }
    # The in-process model runtime verdict (issue #787): the probe picks
    # the GGUF build per machine. Presence-based, so runs agree (D8).
    machine["model_runtime"] = gpu_probe.model_runtime_row(gpu)
    machine["os"] = osrows.os_row()
    machine["pages"] = {
        "large_pages": osrows.large_pages_row(),
        "huge_pages": osrows.huge_pages_row(),
    }
    loopback = osrows.loopback_row()
    machine["loopback"] = {
        "first_family": loopback["first_family"],
        "source": loopback["source"],
    }
    machine["blas"] = {
        "provider": blas.blas_row(),
        "accelerate": blas.accelerate_row(),
    }
    timings: dict[str, Any] = {"schema_version": 1}
    timings["loopback_refusals"] = {
        "refusal_ipv4_ms_band": loopback["refusal_ipv4_ms_band"],
        "refusal_ipv6_ms_band": loopback["refusal_ipv6_ms_band"],
        "source": loopback["source"],
    }
    timings["trials"] = {
        "dram_bandwidth": blas.dram_bandwidth_trial(),
        "blas_thread_sweep": _not_run(),
        "query_bind": trials.bind_trial() if with_trials else _not_run(),
        "vector_scan": (
            kernel_trial.vector_scan_trial(target, **kernel_trial.trial_scale_args(trial_scale))
            if with_trials
            else _not_run()
        ),
        "model_runtime": (
            model_trial.keep_alive_trial(ollama_host, ollama_model) if with_trials else _not_run()
        ),
    }
    sweep_evidence: dict[str, Any] = _not_run()
    if with_trials:
        sweep_evidence = blas.blas_thread_sweep()
        timings["trials"]["blas_thread_sweep"] = sweep_evidence
    timings["degraded"] = {
        "embed_refusal": _embed_refusal_row(loopback),
        "search_lexical_rrf": trials.skip("Not run."),
        "ingest_write_only": trials.skip("Not run."),
        "boot_to_first_use": trials.skip("Not run."),
        "idle_engine": trials.skip("Not run."),
    }
    if with_fixture_rows:
        timings["degraded"].update(trials.degraded_rows(target))
    if with_boot_rows:
        timings["degraded"].update(bootrows.boot_rows())

    machine["fingerprint"] = _fingerprint_payload(machine)
    measured = {**machine, "trials": timings["trials"]}
    payload = bindings.bindings_payload(
        machine["fingerprint"]["id"], bindings.resolve_bindings(measured)
    )
    machine_path = target / MACHINE_FILE
    timings_path = target / TIMINGS_FILE
    bindings_path = target / BINDINGS_FILE
    write_canonical(machine_path, machine)
    write_canonical(timings_path, timings)
    write_canonical(bindings_path, payload)
    return ProbeResult(
        machine=machine,
        timings=timings,
        bindings=payload,
        machine_path=machine_path,
        timings_path=timings_path,
        bindings_path=bindings_path,
        skips=_collect_skips(machine, timings),
        console_note=_print_rates(sweep_evidence),
    )


def _fingerprint_payload(machine: dict[str, Any]) -> dict[str, Any]:
    """The D7 identity: fields plus the derived id."""
    hardware_row = machine["hardware"]
    cores = hardware_row["cores"]
    ram = hardware_row["ram_bytes"]
    blas_row = machine["blas"]["provider"]
    gpu = hardware_row["gpu"]
    cpu_name = cores.get("cpu_name") if isinstance(cores, dict) else None
    gpu_names = gpu.get("models", []) if isinstance(gpu, dict) else []
    id_value = fingerprint_id(
        os_system=machine["os"]["system"],
        os_release=machine["os"]["release"],
        os_version=machine["os"]["version"],
        cpu_name=cpu_name if isinstance(cpu_name, str) else None,
        cores_physical=cores.get("physical") if isinstance(cores, dict) else None,
        ram_bytes=ram.get("bytes") if isinstance(ram, dict) else None,
        numpy_version=_numpy_version(blas_row),
        blas_provider=_blas_provider(blas_row),
        gpu_names=[str(name) for name in gpu_names] if isinstance(gpu_names, list) else [],
    )
    return {"id": id_value}


def _numpy_version(blas_row: Any) -> str | None:
    if isinstance(blas_row, dict) and blas_row.get("numpy_version"):
        return str(blas_row["numpy_version"])
    return None


def _blas_provider(blas_row: Any) -> str | None:
    if isinstance(blas_row, dict) and blas_row.get("provider"):
        return f"{blas_row['provider']}-{blas_row.get('version', '')}".strip("-")
    return None


def _embed_refusal_row(loopback: dict[str, Any]) -> dict[str, Any]:
    """The daemon-absent refusal row: the dead-port walls, in bands."""
    return {
        "ipv4_band": loopback["refusal_ipv4_ms_band"],
        "ipv6_band": loopback["refusal_ipv6_ms_band"],
        "note": "A dead daemon on localhost pays the slow loopback wall.",
        "source": loopback["source"],
    }


def _not_run() -> dict[str, str]:
    return {"status": "skipped", "reason": "Trials were not requested for this run."}


def _print_rates(evidence: dict[str, Any]) -> str | None:
    """The sweep rates as one plain-English console line, or None."""
    rates = evidence.get("gflops")
    if not isinstance(rates, list):
        return None
    pairs = [f"{count}={rate}" for count, rate in zip(evidence["threads"], rates, strict=True)]
    return "BLAS sweep, GFLOP/s: " + " ".join(pairs)


def _collect_skips(machine: dict[str, Any], timings: dict[str, Any]) -> list[str]:
    """Dotted paths of every skip record in either payload (depth 2+)."""
    found: list[str] = []
    for payload in (machine, timings):
        for top_name, section in payload.items():
            if not isinstance(section, dict):
                continue
            for name, row in section.items():
                if isinstance(row, dict) and row.get("status") == "skipped":
                    found.append(f"{top_name}.{name}")
                elif isinstance(row, dict):
                    for inner, row2 in row.items():
                        if isinstance(row2, dict) and row2.get("status") == "skipped":
                            found.append(f"{top_name}.{name}.{inner}")
    return sorted(found)
