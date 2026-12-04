"""The model operations behind the ``corpus-kb models`` family.

One implementation for every surface (zero-drift rule 1):
``installed_ids`` answers "what is here", ``pull_model`` provisions one
target (Ollama tag, HuggingFace weights, or a pip extra through the
layout-aware installer), and ``use_model`` flips the configured model
through the ONE config write-back seam after the dimension guard.
Downloads resume through the provider's own cache (Ollama blob store /
the HuggingFace hub cache); integrity is the provider's digest check.
Everything degrades honestly offline: a failed download is a status
string and a note, never a crash.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import subprocess
import threading
from pathlib import Path

from corpus_kb.models.registry import ModelSpec, spec_for

_OLLAMA_TIMEOUT_S = 1800
_OLLAMA_LIST_TIMEOUT_S = 10.0
_OLLAMA_LIST_KILL_GRACE_S = 0.5


def _run_ollama_list() -> list[str]:
    """Run ``ollama list`` in a daemon thread with a hard post-kill join cap."""
    out: list[str] = []
    proc_box: list[subprocess.Popen[str]] = []

    def _worker() -> None:
        try:
            proc = subprocess.Popen(
                ["ollama", "list"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            proc_box.append(proc)
            stdout, _ = proc.communicate()
            out.extend(stdout.splitlines())
        except OSError:
            return

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    worker.join(_OLLAMA_LIST_TIMEOUT_S)
    if worker.is_alive():
        if proc_box:
            with contextlib.suppress(OSError):
                proc_box[0].kill()
        worker.join(_OLLAMA_LIST_KILL_GRACE_S)
        return []
    return out


async def _ollama_tags() -> set[str]:
    """The locally present Ollama tags (empty when the CLI is absent)."""
    rows = await asyncio.to_thread(_run_ollama_list)
    return {parts[0] for row in rows[1:] if (parts := row.split())}


def _extra_installed(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


_EXTRA_PROBES: dict[str, str] = {"latechunk": "transformers", "ml": "gliner2"}


async def installed_ids() -> set[str]:
    """The registry ids whose model or extra is present locally."""
    tags = await _ollama_tags()
    present: set[str] = set()
    from corpus_kb.models.registry import REGISTRY

    for spec in REGISTRY:
        if spec.provider == "ollama" and spec.target in tags:
            present.add(spec.id)
        elif spec.provider == "hf":
            marker = "huggingface_hub"
            if importlib.util.find_spec(marker) is not None:
                from pathlib import Path as _Path

                hub = _Path.home() / ".cache" / "huggingface" / "hub"
                if any(hub.glob(f"models--{spec.target.replace('/', '--')}*")):
                    present.add(spec.id)
        elif spec.provider == "extra":
            probe = _EXTRA_PROBES.get(spec.id)
            if probe and _extra_installed(probe):
                present.add(spec.id)
    return present


async def _pull_ollama(target: str) -> tuple[str, str]:
    def _run() -> int:
        try:
            result = subprocess.run(
                ["ollama", "pull", target],
                timeout=_OLLAMA_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return 1
        return result.returncode

    code = await asyncio.to_thread(_run)
    if code == 0:
        return "success", f"pulled {target} through Ollama (digest-verified, resumable)."
    return "offline", (
        f"Ollama could not pull {target}. Check the network and the"
        " Ollama daemon, then re-run the same command (the download"
        " resumes from its cache)."
    )


async def _pull_hf(target: str) -> tuple[str, str]:
    def _run() -> tuple[bool, str]:
        try:
            hub = importlib.import_module("huggingface_hub")
        except ImportError:
            return False, "huggingface_hub is missing; install the [ml] extra first."
        try:
            hub.snapshot_download(target)
        except Exception as exc:  # offline, auth, disk: one honest note
            return False, f"the weights download failed: {exc}"
        return True, f"pulled {target} into the HuggingFace hub cache."

    ok, note = await asyncio.to_thread(_run)
    return ("success", note) if ok else ("offline", note)


async def _pull_extra(target: str) -> tuple[str, str]:
    from corpus_kb.install_layout import extra_install_args, extra_install_cwd

    def _run() -> int:
        try:
            result = subprocess.run(
                extra_install_args(target),
                cwd=extra_install_cwd(),
                timeout=900,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return 1
        return result.returncode

    code = await asyncio.to_thread(_run)
    if code == 0:
        return "success", f"installed the [{target}] extra through pip."
    return "offline", f"pip could not install the [{target}] extra; read the output above."


async def pull_model(target: str, hf_repo: str | None = None) -> tuple[str, str, str]:
    """Pull one target: (status, provider, note). Never raises.
    ``hf_repo`` extends an extra pull with the HF weights the extra
    needs (W2-c); a weights failure after the install reports it.
    """
    spec = spec_for(target)
    if spec is None:
        return (
            "unknown_target",
            "",
            "No known model or extra matches the target. Run: corpus-kb models list",
        )
    if spec.provider == "ollama":
        status, note = await _pull_ollama(spec.target)
    elif spec.provider == "hf":
        status, note = await _pull_hf(spec.target)
    else:
        status, note = await _pull_extra(spec.target)
        if hf_repo is not None:
            weights_status, weights_note = await _pull_hf(hf_repo)
            note = f"{note} {weights_note}"
            if status == "success":
                status = weights_status
    return status, spec.provider, note


def dimension_guard(spec: ModelSpec, configured_dims: int) -> tuple[bool, str]:
    """The ``models use`` width check: (allowed, refusal reason).

    The store width is fixed at creation (halfvec(2560) shipped); a model
    of another width needs the W4-c2 migration first, so the flip refuses
    with the exact command.
    """
    if spec.native_dims is None or spec.native_dims == configured_dims:
        return True, ""
    return False, (
        f"{spec.target} is {spec.native_dims}d but the configured width"
        f" is {configured_dims}d. Run: corpus-kb migrate-width --dimensions"
        f" {spec.native_dims} --backend duckdb (or postgres), then re-embed."
    )


async def use_model(target: str, config_path: Path) -> tuple[str, str, str]:
    """Flip the configured model through the config write-back seam.

    Returns (status, model, note): ``success`` with the applied summary,
    ``refused`` with the dimension-guard reason, ``unknown_target``, or
    ``error`` when the write-back fails (the note names the manual fix).
    ``embedding`` targets set embedding.model, ``llm`` targets set
    judge.model, ``reranker`` targets set reranking.model (with the
    llama-server note, because Ollama cannot serve rerankers).
    """
    from corpus_kb._setup.config_writeback import write_model_key
    from corpus_kb.config import load_config

    spec = spec_for(target)
    if spec is None:
        return "unknown_target", target, "No known model matches. Run: corpus-kb models list"
    cfg = load_config()
    dims = int((cfg.get("embedding") or {}).get("dimensions") or 0)
    allowed, reason = dimension_guard(spec, dims)
    if not allowed:
        return "refused", spec.target, reason
    block, key = "", ""
    try:
        block, key = _model_slot(spec)
        write_model_key(config_path, block, key, spec.target)
    except ValueError as exc:
        return "error", spec.target, f"the flip failed: {exc}"
    except OSError as exc:
        return (
            "error",
            spec.target,
            f"the flip failed: {exc}. Set {block}.{key} = {spec.target} in {config_path} manually.",
        )
    note = f"Set {block}.{key} = {spec.target} in {config_path}."
    if spec.kind == "reranker":
        note += " Serve the GGUF with llama-server; Ollama has no rerank endpoint."
    return "success", spec.target, note + " Restart the server to load it."


_MODEL_SLOTS: dict[str, tuple[str, str]] = {
    "embedding": ("embedding", "model"),
    "llm": ("judge", "model"),
    "reranker": ("reranking", "model"),
}


def _model_slot(spec: ModelSpec) -> tuple[str, str]:
    """The config block and key one model kind flips."""
    slot = _MODEL_SLOTS.get(spec.kind)
    if slot is None:
        raise ValueError(f"model kind {spec.kind!r} has no config slot")
    return slot


__all__ = ["dimension_guard", "installed_ids", "pull_model", "use_model"]
