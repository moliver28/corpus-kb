"""The capability provisions: the setup helpers moved into rows (F1).

The audit's provision helpers (H3, H5, H7, H8, H9, H4) moved here from
``_setup`` (design F1 Files list). Each body is carried over unchanged;
the collaborators it read at module scope ride along as call-time
imports, so the established patch seams (``setup_common``,
``setup_stack``, ``install.confirm``) keep working. ``_setup.setup_pulls``,
``_setup.setup_steps``, ``_setup.setup_duckdb``,
``_setup.setup_duckdb_extensions``, and ``install`` re-export the moved
names, so every historical import and patch surface holds.

New provisions follow the row contract: install only the named part,
degrade to one honest note, and never act when the row's own
dependency is absent (Law 3). They run in ``row_provisions``; the moved
helpers keep their historical bodies and call shapes.
"""

from __future__ import annotations

import importlib
import shutil
import subprocess

from corpus_kb._setup import setup_assets, setup_common, setup_stack

#: Image pulls can move several GB; the default 300s cap is too tight.
IMAGE_PULL_TIMEOUT = 1800


def _ollama_installed() -> bool:
    """True when an ``ollama`` executable sits on PATH (test seam)."""
    return shutil.which("ollama") is not None


def start_ollama_steps(models: list[str]) -> tuple[str, ...]:
    """The E9 two steps as lines: start Ollama, then one pull command per model."""
    return ("Start Ollama.", *(f"Then run: corpus-kb models pull {model}" for model in models))


def _print_start_ollama_steps(models: list[str]) -> None:
    """Print the E9 two steps (the lines :func:`start_ollama_steps` builds)."""
    for line in start_ollama_steps(models):
        print(f"  {line}")


def setup_compose_pull(compose_cmd: str, apply: bool, agreed: bool | None = None) -> int:
    """Pull the compose stack images (``docker compose pull``) when confirmed.

    ``agreed=None`` asks on the calling thread; a boolean consent (the
    concurrent pair collects it before the downloads start) skips the
    prompt.
    """
    compose_file = setup_assets.resolve_setup_asset(setup_assets.COMPOSE_FILE)
    if compose_file is None:
        print("  ERROR: compose.yaml not found.")
        print("  Looked inside the installed package and at the checkout root.")
        return 1
    if not apply:
        return 0
    if agreed is None:
        agreed = setup_stack._confirm_fn()("Pull the Docker images for the compose stack.")
    if not agreed:
        print("  Skipped.")
        return 0
    parts = compose_cmd.split()
    cmd = [*parts, "-f", str(compose_file), "pull"]
    return setup_stack._run_cmd(cmd, cwd=setup_stack.REPO_ROOT.parent, timeout=IMAGE_PULL_TIMEOUT)


def collect_model_consents() -> list[tuple[str, bool]]:
    """Per required model: (model, agreed), asked in the declared order."""
    from corpus_kb._setup.setup_steps import SETUP_REQUIRED_MODELS

    return [
        (model, setup_stack._confirm_fn()(f"Pull Ollama model '{model}'."))
        for model in SETUP_REQUIRED_MODELS
    ]


def pull_models_consents(consents: list[tuple[str, bool]]) -> int:
    """Pull each agreed model in order; a declined model prints its skip line.

    Before the first pull, one ``GET {embedding.base_url}/api/tags`` probe
    (issue #634) collects the tags Ollama already has; a present model
    prints its skip line and starts no download. When Ollama is
    installed but does not answer the probe, the pulls SKIP and setup
    prints the E9 two steps (start Ollama, then ``corpus-kb models
    pull``); a pull never runs, so it never auto-starts the app. With
    no ``ollama`` binary at all there is nothing to auto-start, and the
    pull attempt fails honestly like it does today.
    """
    exit_code = 0
    present: set[str] | None = None
    if any(agreed for _model, agreed in consents):
        present = setup_common.ollama_present_models(setup_common.embedding_base_url())
        if present is None and _ollama_installed():
            for model, agreed in consents:
                if not agreed:
                    print(f"  Skipped {model}.")
            _print_start_ollama_steps([model for model, agreed in consents if agreed])
            return 0
    for model, agreed in consents:
        if not agreed:
            print(f"  Skipped {model}.")
            continue
        if present is not None and model in present:
            print(f"  {model} already present — skipped.")
            continue
        exit_code |= setup_stack._run_cmd(["ollama", "pull", model], timeout=600)
    return exit_code


def setup_pull_models(apply: bool, consents: list[tuple[str, bool]] | None = None) -> int:
    """Pull the models required by the default configuration.

    ``consents=None`` asks on the calling thread; the concurrent pair
    passes the consents it collected earlier so prompts never race the
    downloads. Dry runs and declined models keep the historical lines.
    Models Ollama already has skip the download (issue #634).
    """
    if not apply:
        from corpus_kb._setup.setup_steps import SETUP_REQUIRED_MODELS

        for model in SETUP_REQUIRED_MODELS:
            print(f"  (dry run) ollama pull {model}")
        return 0
    if consents is None:
        consents = collect_model_consents()
    return pull_models_consents(consents)


def install_ollama_model(model: str, apply: bool) -> int:
    """Pull the legacy ``install`` command's recommended model if confirmed.

    The same tags check the models step uses (issue #634): a model
    Ollama already has prints its skip line and starts no download.
    When Ollama is installed but does not answer the probe, the pull
    skips with the E9 two steps instead of running (and possibly
    auto-starting the app). With no ``ollama`` binary the pull runs as
    today and its failure propagates. ``install`` re-exports this
    function, so the historical ``install.install_ollama_model`` patch
    surface keeps working.
    """
    print(f"\n[Step 3/5] Ollama model: {model}")
    if not apply or not setup_stack._confirm_fn()(f"Pull Ollama model '{model}'."):
        print("  Skipped.")
        return 0
    present = setup_common.ollama_present_models(setup_common.embedding_base_url())
    if present is not None and model in present:
        print(f"  {model} already present — skipped.")
        return 0
    if present is None and _ollama_installed():
        _print_start_ollama_steps([model])
        return 0

    result = subprocess.run(["ollama", "pull", model])
    return result.returncode


# HuggingFace weight ids pre-pulled by setup: the first `ml`-backend ingest
# never blocks on a download mid-pipeline (Living Corpus W1). Weights ship
# through huggingface_hub snapshot_download.
_EXTRACTION_WEIGHTS: tuple[str, ...] = (
    "fastino/gliner2-large-v1",
    "knowledgator/gliner-relex-large-v1.0",
)


def install_extraction_weights(apply: bool) -> int:
    """Pre-pull GLiNER2 + GLiNER-Relex weights if confirmed.

    Degrades honestly: no huggingface_hub, no network, or a declined
    prompt only prints a note. The extraction fallback chain covers a
    missing model at ingest time.
    """
    print("\n[Step 3b/5] Extraction model weights (GLiNER2 + Relex)")
    # String import: huggingface_hub ships in the [ml] extra, which CI never
    # installs — importlib keeps pyright and extras-less jobs green.
    try:
        snapshot_download = importlib.import_module("huggingface_hub").snapshot_download
    except ImportError:
        print("  Skipped: huggingface_hub not installed (pip install '.[ml]').")
        return 0
    from corpus_kb._setup.setup_steps import _confirm_fn

    if not apply or not _confirm_fn()(
        f"Download {len(_EXTRACTION_WEIGHTS)} extraction model weight sets."
    ):
        print("  Skipped.")
        return 0
    failed = 0
    for weight_id in _EXTRACTION_WEIGHTS:
        try:
            snapshot_download(weight_id)
            print(f"  OK: {weight_id}")
        except Exception as exc:
            failed += 1
            print(f"  Failed: {weight_id}: {exc}")
    if failed:
        print(f"  {failed} weight download(s) failed; ingest will fall back honestly.")
    return 0


def quickstart_pull_model(model: str) -> int:
    """Run ``ollama pull`` in the foreground (output streams to the user).

    The quickstart machine calls this only after its own ``/api/tags``
    probe answered, so a pull here never starts with Ollama down (Law 3).
    """
    result = subprocess.run(["ollama", "pull", model], check=False)
    return result.returncode


__all__ = [
    "IMAGE_PULL_TIMEOUT",
    "collect_model_consents",
    "install_extraction_weights",
    "install_ollama_model",
    "pull_models_consents",
    "quickstart_pull_model",
    "setup_compose_pull",
    "setup_pull_models",
    "start_ollama_steps",
]
