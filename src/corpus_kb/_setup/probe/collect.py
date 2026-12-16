"""The install probe: assemble every row, write the two output files.

``run_probe`` collects the plan's Wave 0 row set: the design §4 layered
rows and the §14 additions, minus the deferred Model-runtime and Disk
rows, plus the degraded rows of the latency plan. It then writes
``machine.json`` and ``kernel_bindings.json`` canonically. Every row
degrades to an honest skip record when its source is absent; the probe
never fails because a machine lacks a sensor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from corpus_kb._setup.probe import blas, hardware, isa, osrows, trials
from corpus_kb._setup.probe.writers import (
    BINDINGS_FILE,
    MACHINE_FILE,
    bindings_payload,
    fingerprint_id,
    resolve_bindings,
    write_canonical,
)

#: Location of the fixture store and output files when no directory is given.
DEFAULT_OUT_DIR = Path.home() / ".corpus-kb" / "probe"


@dataclass
class ProbeResult:
    """Outcome of one probe run: the two payloads and where they went."""

    machine: dict[str, Any]
    bindings: dict[str, Any]
    machine_path: Path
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
) -> ProbeResult:
    """Run every probe row and write the two canonical output files."""
    target = Path(out_dir) if out_dir is not None else DEFAULT_OUT_DIR
    machine: dict[str, Any] = {"schema_version": 1}

    cim = hardware._powershell_cim()
    isa_row = isa.isa_row()
    isa_row["os_feature_api"] = isa.os_feature_cross_check()
    cores = hardware.cores_row(cim)
    cache = hardware.cache_row(cim)
    topology = hardware.memory_topology_row(cim)
    ram = hardware.ram_bytes_row(cim)
    gpu = hardware.gpu_row()
    machine["hardware"] = {
        "isa": isa_row,
        "cores": cores,
        "cache": cache,
        "memory_topology": topology,
        "ram_bytes": ram,
        "gpu": gpu,
        "memory_model": hardware.memory_model_row(gpu),
    }
    machine["os"] = osrows.os_row()
    machine["pages"] = {
        "large_pages": osrows.large_pages_row(),
        "huge_pages": osrows.huge_pages_row(),
    }
    machine["loopback"] = osrows.loopback_row()
    machine["blas"] = {
        "provider": blas.blas_row(),
        "accelerate": blas.accelerate_row(),
    }
    machine["trials"] = {
        "dram_bandwidth": blas.dram_bandwidth_trial(),
        "blas_thread_sweep": _not_run(),
        "query_bind": trials.bind_trial() if with_trials else _not_run(),
    }
    sweep_evidence: dict[str, Any] = _not_run()
    if with_trials:
        sweep_evidence = blas.blas_thread_sweep()
        machine["trials"]["blas_thread_sweep"] = _sweep_profile_row(sweep_evidence)
    machine["degraded"] = {
        "embed_refusal": _embed_refusal_row(machine["loopback"]),
        "search_lexical_rrf": trials.skip("Not run."),
        "ingest_write_only": trials.skip("Not run."),
    }
    if with_fixture_rows:
        machine["degraded"].update(trials.degraded_rows(target))

    machine["fingerprint"] = _fingerprint_payload(machine)
    bindings = bindings_payload(machine["fingerprint"]["id"], resolve_bindings(machine))
    machine_path = target / MACHINE_FILE
    bindings_path = target / BINDINGS_FILE
    write_canonical(machine_path, machine)
    write_canonical(bindings_path, bindings)
    return ProbeResult(
        machine=machine,
        bindings=bindings,
        machine_path=machine_path,
        bindings_path=bindings_path,
        skips=_collect_skips(machine),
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


def _sweep_profile_row(evidence: dict[str, Any]) -> dict[str, Any]:
    """Keep only the deterministic sweep keys for machine.json.

    The measured rates go to the run console (the caller prints them);
    they sit inside the 2x decision margin between plateau thread
    counts, so a winner would not be stable between runs (D3/D4).
    """
    if evidence.get("status") == "skipped" or "gflops" not in evidence:
        return evidence
    return {key: evidence[key] for key in ("threads", "matrix", "source")}


def _print_rates(evidence: dict[str, Any]) -> str | None:
    """The sweep rates as one plain-English console line, or None."""
    rates = evidence.get("gflops")
    if not isinstance(rates, list):
        return None
    pairs = [f"{count}={rate}" for count, rate in zip(evidence["threads"], rates, strict=True)]
    return "BLAS sweep, GFLOP/s: " + " ".join(pairs)


def _collect_skips(machine: dict[str, Any]) -> list[str]:
    """Dotted paths of every skip record in the payload (depth 2+)."""
    found: list[str] = []
    for top_name, section in machine.items():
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
