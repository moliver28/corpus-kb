"""The pull steps setup runs concurrently (W1 install ease).

``docker compose pull`` and the Ollama model pulls are the two slow
network steps of ``corpus-kb setup``, so the installer runs them side by
side. This module owns the pull steps — the concurrent pair's two
stages and the legacy ``install`` command's single-model pull — and the
consent collectors the pair uses to ask every question on one thread
before the downloads start. The pair itself lives in
``install._run_pull_pair``; ``install`` re-exports the functions here so
the historical ``install.<name>`` test patch surface keeps working.

Patch seam: collaborators (``setup_assets``, ``_run_cmd``, the
``setup_common`` Ollama tags probe) resolve through their modules at
CALL time, so tests patch them in one place, exactly like the
``confirm`` seam.
"""

from __future__ import annotations

import subprocess

from corpus_kb._setup import setup_assets, setup_common, setup_stack
from corpus_kb._setup.setup_steps import SETUP_REQUIRED_MODELS

#: Image pulls can move several GB; the default 300s cap is too tight.
IMAGE_PULL_TIMEOUT = 1800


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
    return [
        (model, setup_stack._confirm_fn()(f"Pull Ollama model '{model}'."))
        for model in SETUP_REQUIRED_MODELS
    ]


def pull_models_consents(consents: list[tuple[str, bool]]) -> int:
    """Pull each agreed model in order; a declined model prints its skip line.

    Before the first pull, one ``GET {embedding.base_url}/api/tags`` probe
    (issue #634) collects the tags Ollama already has; a present model
    prints its skip line and starts no download. When Ollama does not
    answer the probe, nothing skips: every agreed model pulls, and an
    unreachable Ollama fails honestly like it does today.
    """
    exit_code = 0
    present: set[str] | None = None
    if any(agreed for _model, agreed in consents):
        present = setup_common.ollama_present_models(setup_common.embedding_base_url())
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
    When Ollama does not answer, nothing skips and the pull runs as
    today. ``install`` re-exports this function, so the historical
    ``install.install_ollama_model`` patch surface keeps working.
    """
    print(f"\n[Step 3/5] Ollama model: {model}")
    if not apply or not setup_stack._confirm_fn()(f"Pull Ollama model '{model}'."):
        print("  Skipped.")
        return 0
    present = setup_common.ollama_present_models(setup_common.embedding_base_url())
    if present is not None and model in present:
        print(f"  {model} already present — skipped.")
        return 0

    result = subprocess.run(["ollama", "pull", model])
    return result.returncode


__all__ = [
    "IMAGE_PULL_TIMEOUT",
    "collect_model_consents",
    "install_ollama_model",
    "pull_models_consents",
    "setup_compose_pull",
    "setup_pull_models",
]
