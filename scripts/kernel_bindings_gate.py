"""The kernel-binding drift gate (latency pass Wave RA, rule 10).

Stdlib only; no project dependency install is needed. The script loads
the runtime reader (``corpus_kb/kernels/bindings_reader.py``), the
keep-alive reader (``corpus_kb/rag/keep_alive_settings.py``), and the
probe writer constants (``corpus_kb/_setup/probe/writers.py``) straight
from their file paths, so the gate exercises the SHIPPED readers without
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
- the model_runtime keep-alive rides through when measured, and every
  drift shape omits it (the lane default holds);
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
SETTINGS_PATH = REPO_ROOT / "src" / "corpus_kb" / "rag" / "keep_alive_settings.py"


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
            "model_runtime": {"chosen": "30m", "decided_by": "measured"},
        },
    }
    return json.dumps(machine), json.dumps(bindings)


def _model_fixtures(
    settings: ModuleType, base: Path, machine_text: str, bindings_text: str
) -> list[str]:
    """The model_runtime fixture matrix; return the contract breaches.

    The measured keep-alive binding rides through; every drift shape
    omits it (the lane default holds).
    """
    failures: list[str] = []
    model_resolve = settings.resolve_model_runtime_binding
    binding = model_resolve(base / "missing")
    if binding.keep_alive is not None or binding.source != "default":
        failures.append("missing files must omit keep-alive with the default source")
    _write_pair(base / "model-measured", machine_text, bindings_text)
    binding = model_resolve(base / "model-measured")
    if not (binding.source == "recorded" and binding.keep_alive == "30m"):
        failures.append(f"a measured keep-alive binding must reach the runtime, got {binding}")

    def mutate_to(name: str, family: dict) -> Path:
        parsed = json.loads(bindings_text)
        parsed["bindings"]["model_runtime"] = family
        fixture = base / name
        _write_pair(fixture, machine_text, json.dumps(parsed))
        return fixture

    cold = mutate_to("model-cold", {"chosen": "cold", "decided_by": "measured"})
    binding = model_resolve(cold)
    if binding.keep_alive is not None or binding.source != "recorded":
        failures.append("a measured cold verdict must omit keep-alive, recorded")
    unmeasured = mutate_to("model-unmeasured", {"chosen": "30m", "decided_by": "default"})
    binding = model_resolve(unmeasured)
    if binding.keep_alive is not None or binding.source != "default":
        failures.append("an unmeasured keep-alive row must omit (the lane default)")
    stale = base / "stale-bindings"
    binding = model_resolve(stale)
    if binding.keep_alive is not None or binding.source != "default":
        failures.append("a stale bindings schema must omit keep-alive")
    binding = model_resolve(base / "malformed")
    if binding.keep_alive is not None or binding.source != "default":
        failures.append("malformed JSON must omit keep-alive, never raise")
    return failures


def _run_fixtures(reader: ModuleType, settings: ModuleType) -> list[str]:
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

        failures.extend(_model_fixtures(settings, base, machine_text, bindings_text))
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Kernel-binding drift gate: stale probe results re-derive, never fail."
    )
    parser.parse_args(argv)
    reader = _load_module("gate_bindings_reader", READER_PATH)
    writers = _load_module("gate_probe_writers", WRITERS_PATH)
    settings = _load_module("gate_keep_alive_settings", SETTINGS_PATH)
    failures: list[str] = []

    if reader.PROBE_SCHEMA_VERSION != writers.PROBE_SCHEMA_VERSION:
        failures.append(
            "schema lockstep: the reader pins version"
            f" {reader.PROBE_SCHEMA_VERSION}, the writer {writers.PROBE_SCHEMA_VERSION}"
        )
    if settings.PROBE_SCHEMA_VERSION != reader.PROBE_SCHEMA_VERSION:
        failures.append(
            "schema lockstep: the keep-alive reader pins version"
            f" {settings.PROBE_SCHEMA_VERSION}, the kernel reader {reader.PROBE_SCHEMA_VERSION}"
        )
    for name in ("MACHINE_FILE", "BINDINGS_FILE", "PROBE_DIR"):
        if getattr(settings, name) != getattr(reader, name):
            failures.append(f"artifact lockstep: {name} differs between the two readers")
    failures.extend(_run_fixtures(reader, settings))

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
