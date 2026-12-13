"""New-capability provisions (F1): pip-backed rows and honest notes.

Law 3 shapes every provision: when the row's own dependency is absent
(no wheel on the network, no writable environment), it returns one
honest note and acts never. Downloads that corpus-kb starts are
visible (one progress line) and digest-checked where the upstream pin
has one.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import subprocess
import sys
import tempfile
from pathlib import Path

from corpus_kb.registry.capabilities.base import ProvisionResult

#: Bounded wait for one pip invocation (extras and single wheels).
PIP_TIMEOUT_S = 900


def pip_install(args: list[str], *, progress: str = "") -> ProvisionResult:
    """Run one pip install with a bounded wait and one honest note.

    ``progress`` prints before the run so a download is never silent.
    The argv arrives fully formed (the layout helpers build it).
    """
    if progress:
        print(f"  {progress}")
    try:
        proc = subprocess.run(args, timeout=PIP_TIMEOUT_S, check=False)
    except OSError as exc:
        return ProvisionResult(ok=False, note=f"pip could not run: {exc}")
    except subprocess.TimeoutExpired:
        return ProvisionResult(
            ok=False,
            note=f"pip ran past {PIP_TIMEOUT_S}s and was stopped; re-run the same command.",
        )
    if proc.returncode != 0:
        return ProvisionResult(
            ok=False, note="pip failed; read its output above, then re-run the same command."
        )
    return ProvisionResult(ok=True, note="pip finished.")


def extra_install_result(extra: str) -> ProvisionResult:
    """Install one ``[extra]`` through the layout-aware installer."""
    from corpus_kb.install_layout import extra_install_args, extra_install_cwd

    try:
        proc = subprocess.run(
            extra_install_args(extra),
            cwd=extra_install_cwd(),
            timeout=PIP_TIMEOUT_S,
            check=False,
        )
    except OSError as exc:
        return ProvisionResult(ok=False, note=f"pip could not run: {exc}")
    except subprocess.TimeoutExpired:
        return ProvisionResult(
            ok=False,
            note=f"pip ran past {PIP_TIMEOUT_S}s and was stopped; re-run the same command.",
        )
    if proc.returncode != 0:
        return ProvisionResult(
            ok=False,
            note=f"pip failed for [{extra}]; read its output above, then re-run the same command.",
        )
    return ProvisionResult(ok=True, note=f"installed the [{extra}] extra.")


def torch_install_result() -> ProvisionResult:
    """Provision torch (M6): the resolver's default wheel (CPU by default).

    The review's R29 records the CPU default; the note names where the
    CUDA wheel choice lives (a GPU row is probe-only in this wave).
    """
    result = pip_install(
        [sys.executable, "-m", "pip", "install", "torch"],
        progress="Installing torch (a large download; the CPU wheel is the default)...",
    )
    if result.ok:
        return ProvisionResult(ok=True, note="torch installed.")
    return result


#: The spaCy model unstructured 0.27 pins (nlp/tokenize.py): one URL, one
#: digest, one version. The probe checks presence; this provision pins.
SPACY_MODEL_NAME = "en_core_web_sm"
SPACY_MODEL_VERSION = "3.8.0"
SPACY_MODEL_URL = (
    "https://github.com/explosion/spacy-models/releases/download/"
    f"{SPACY_MODEL_NAME}-{SPACY_MODEL_VERSION}/"
    f"{SPACY_MODEL_NAME}-{SPACY_MODEL_VERSION}-py3-none-any.whl"
)
SPACY_MODEL_SHA256 = "1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85"

_spacy_attempted = False


def reset_spacy_attempt() -> None:
    """Test seam: clear the once-per-process spaCy attempt."""
    global _spacy_attempted
    _spacy_attempted = False


def ensure_spacy_model_sync() -> ProvisionResult:
    """The partition-entry hook: probe, then provision with a visible path.

    Runs once per process. When the model is present it returns at once.
    When it is missing, the download is visible (one progress line), the
    wheel is verified against the pinned digest, and a failure prints
    one honest note — the silent site-packages download (audit M1/R03)
    gains its visible, checked path.
    """
    global _spacy_attempted
    from corpus_kb.registry.capabilities.probes import probe_spacy_present_sync

    if probe_spacy_present_sync():
        return ProvisionResult(ok=True, note="present")
    if _spacy_attempted:
        return ProvisionResult(ok=False, note="the spaCy model is still missing.")
    _spacy_attempted = True
    print(f"  Downloading the spaCy model {SPACY_MODEL_NAME} {SPACY_MODEL_VERSION} (one time)...")
    result = install_pinned_wheel(
        SPACY_MODEL_URL, SPACY_MODEL_SHA256, f"{SPACY_MODEL_NAME} {SPACY_MODEL_VERSION}"
    )
    if result.ok:
        importlib.invalidate_caches()
        print(f"  {SPACY_MODEL_NAME} installed.")
    else:
        print(f"  {result.note}")
    return result


def install_pinned_wheel(url: str, sha256: str, label: str) -> ProvisionResult:
    """Download one wheel, verify its digest, and pip-install it.

    A digest mismatch deletes the file and stops: a tampered or
    truncated wheel never reaches pip.
    """
    import httpx

    try:
        with httpx.Client(timeout=120.0, follow_redirects=True) as client:
            response = client.get(url)
            response.raise_for_status()
            payload = response.content
    except Exception as exc:
        return ProvisionResult(ok=False, note=f"the {label} download failed: {exc}")
    digest = hashlib.sha256(payload).hexdigest()
    if digest != sha256:
        return ProvisionResult(
            ok=False,
            note=f"the {label} wheel digest did not match the pin; nothing was installed.",
        )
    import os

    handle, path_str = tempfile.mkstemp(suffix=".whl")
    os.close(handle)
    path = Path(path_str)
    try:
        with path.open("wb") as out:
            out.write(payload)
        result = pip_install([sys.executable, "-m", "pip", "install", "--no-deps", str(path)])
        if not result.ok:
            return ProvisionResult(ok=False, note=f"the {label} install failed: {result.note}")
        return ProvisionResult(ok=True, note=f"installed {label}.")
    except OSError as exc:
        return ProvisionResult(ok=False, note=f"could not stage the {label} wheel: {exc}")
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def uv_pip_install_args(args: list[str], uv_path: str) -> list[str]:
    """The ``uv pip`` argv that installs the same target in this venv.

    ``args`` arrives fully formed (the layout helpers build it). A
    venv without the pip module (``uv venv``) runs the same install
    verb and target tail through the ``uv pip`` CLI against this
    interpreter.
    """
    if args[:3] != [sys.executable, "-m", "pip"]:
        return args
    return [uv_path, "pip", "install", "--python", sys.executable, *args[4:]]


__all__ = [
    "PIP_TIMEOUT_S",
    "SPACY_MODEL_NAME",
    "SPACY_MODEL_SHA256",
    "SPACY_MODEL_URL",
    "SPACY_MODEL_VERSION",
    "ensure_spacy_model_sync",
    "extra_install_result",
    "install_pinned_wheel",
    "pip_install",
    "reset_spacy_attempt",
    "torch_install_result",
    "uv_pip_install_args",
]
