"""The kernel-binding drift gate (latency pass Wave RA, rule 10).

Stdlib only; no project dependency install is needed. The script loads
the runtime reader (``corpus_kb/kernels/bindings_reader.py``) and the
probe writer constants (``corpus_kb/_setup/probe/writers.py``) straight
from their file paths, so the gate exercises the SHIPPED reader without
importing the kernel package's numpy/pyarrow baggage.

The fixture matrix pins the re-derive contract (the design §4 fallback:
every kernel's default binding is the numpy/SQL one, and a machine whose
probe result is old or absent still runs):

- both artifacts missing -> the default binding, no error;
- a stale ``machine.json`` ``schema_version`` -> re-derive;
- a stale ``kernel_bindings.json`` ``schema_version`` -> re-derive;
- a fingerprint mismatch between the pair -> re-derive;
- malformed JSON -> re-derive;
- a valid pair -> the recorded variant reaches the runtime;
- the reader's schema constant equals the probe writer's (drift lockstep).

Every drift shape must return a value with ``source == "default"`` and a
printed note — never an exception.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
READER_PATH = REPO_ROOT / "src" / "corpus_kb" / "kernels" / "bindings_reader.py"
WRITERS_PATH = REPO_ROOT / "src" / "corpus_kb" / "_setup" / "probe" / "writers.py"


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _write_pair(dir_path: Path, machine: str, bindings: str) -> None:
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / "machine.json").write_text(machine, encoding="utf-8")
    (dir_path / "kernel_bindings.json").write_text(bindings, encoding="utf-8")


def _valid_pair(reader: ModuleType, chosen: str = "blas_float32") -> tuple[str, str]:
    machine = {
        "schema_version": reader.PROBE_SCHEMA_VERSION,
        "fingerprint": {"id": "sha256:gate-fingerprint"},
    }
    bindings = {
        "schema_version": reader.PROBE_SCHEMA_VERSION,
        "fingerprint_id": "sha256:gate-fingerprint",
        "bindings": {
            "vector_scan": {"chosen": chosen, "decided_by": "measured"},
        },
    }
    return json.dumps(machine), json.dumps(bindings)


def _run_fixtures(reader: ModuleType) -> list[str]:
    """Run the drift fixture matrix; return the list of contract breaches."""
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="kb-gate-") as tmp:
        base = Path(tmp)

        def resolve(fixture: Path):
            return reader.resolve_vector_scan_binding(fixture)

        binding = resolve(base / "missing")
        if binding.source != "default" or binding.variant != "default":
            failures.append("missing files must return the default binding")

        machine_text, bindings_text = _valid_pair(reader)

        _write_pair(base / "valid", machine_text, bindings_text)
        binding = resolve(base / "valid")
        if not (binding.source == "recorded" and binding.variant == "blas_float32"):
            failures.append(f"a valid pair must record its variant, got {binding}")

        # Wave 5 variants: the reader must pass a recorded win through
        # and keep the runtime seat (the search module dispatches).
        for variant in sorted(reader.KNOWN_VARIANTS["vector_scan"]):
            machine_text, bindings_text = _valid_pair(reader, chosen=variant)
            _write_pair(base / f"variant-{variant}", machine_text, bindings_text)
            binding = resolve(base / f"variant-{variant}")
            if not (binding.source == "recorded" and binding.variant == variant):
                failures.append(f"the known variant {variant} must reach the runtime")

        machine = json.loads(machine_text)
        machine["schema_version"] = reader.PROBE_SCHEMA_VERSION + 1
        _write_pair(base / "stale-machine", json.dumps(machine), bindings_text)
        if resolve(base / "stale-machine").source != "default":
            failures.append("a stale machine.json schema must re-derive with a note")

        parsed = json.loads(bindings_text)
        parsed["schema_version"] = reader.PROBE_SCHEMA_VERSION + 1
        _write_pair(base / "stale-bindings", machine_text, json.dumps(parsed))
        if resolve(base / "stale-bindings").source != "default":
            failures.append("a stale kernel_bindings.json schema must re-derive")

        parsed = json.loads(bindings_text)
        parsed["fingerprint_id"] = "sha256:different-machine"
        _write_pair(base / "fingerprint", machine_text, json.dumps(parsed))
        if resolve(base / "fingerprint").source != "default":
            failures.append("a fingerprint mismatch must re-derive")

        _write_pair(base / "malformed", "{not json", "]: broken")
        if resolve(base / "malformed").source != "default":
            failures.append("malformed JSON must re-derive, never raise")

        parsed = json.loads(bindings_text)
        parsed["bindings"]["vector_scan"]["chosen"] = "unobtainium"
        _write_pair(base / "unknown-variant", machine_text, json.dumps(parsed))
        if resolve(base / "unknown-variant").source != "default":
            failures.append("an unknown variant must fall back to the default")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Kernel-binding drift gate: stale probe results re-derive, never fail."
    )
    parser.parse_args(argv)
    reader = _load_module("gate_bindings_reader", READER_PATH)
    writers = _load_module("gate_probe_writers", WRITERS_PATH)
    failures: list[str] = []

    if reader.PROBE_SCHEMA_VERSION != writers.PROBE_SCHEMA_VERSION:
        failures.append(
            "schema lockstep: the reader pins version"
            f" {reader.PROBE_SCHEMA_VERSION}, the writer {writers.PROBE_SCHEMA_VERSION}"
        )
    failures.extend(_run_fixtures(reader))

    if failures:
        print(f"[kernel-bindings] FAIL: {len(failures)} contract breach:", file=sys.stderr)
        for line in failures:
            print(f"  {line}", file=sys.stderr)
        return 1
    print(
        "[kernel-bindings] contract: every drift shape re-derives to the default"
        " binding and never raises; the schema lockstep with the probe writer holds."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
