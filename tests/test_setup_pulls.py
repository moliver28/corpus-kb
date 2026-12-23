"""Tests for the pull steps setup runs concurrently (install-ease W1).

The compose pull and the model pulls are the two slow network steps of
setup. These tests drive the error, dry-run, consent, and skip paths of
``setup_pulls`` directly, so a missing asset or a declined prompt
prints its line and never starts a download. The ``/api/tags`` probe is
patched at its ``setup_common`` seam, so no test touches the network.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from corpus_kb._setup import setup_assets, setup_common, setup_stack
from corpus_kb._setup.setup_pulls import (
    collect_model_consents,
    install_ollama_model,
    pull_models_consents,
    setup_compose_pull,
    setup_pull_models,
)
from corpus_kb._setup.setup_steps import SETUP_REQUIRED_MODELS

# The helper bodies moved into the capability table (moving-parts F1);
# the patch module follows them so these seams stay the one place.
from corpus_kb.registry.capabilities import provisions as setup_pulls_module


def _write_compose(tmp_path: Path) -> Path:
    """Write a fake compose.yaml and return its path."""
    compose = tmp_path / "compose.yaml"
    compose.write_text("services: {}\n", encoding="utf-8")
    return compose


def _record_runs(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Patch ``setup_stack._run_cmd`` to record commands and return 0."""
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> int:
        commands.append(cmd)
        return 0

    monkeypatch.setattr(setup_stack, "_run_cmd", fake_run)
    return commands


def _patch_tags_probe(monkeypatch: pytest.MonkeyPatch, present: set[str] | None) -> list[str]:
    """Patch the tags probe seam to answer ``present``; record probed URLs."""
    probed: list[str] = []

    def fake_probe(base_url: str) -> set[str] | None:
        probed.append(base_url)
        return present

    monkeypatch.setattr(setup_common, "ollama_present_models", fake_probe)
    monkeypatch.setattr(setup_common, "embedding_base_url", lambda: "http://localhost:11434")
    return probed


class _FakeSubprocess:
    """A subprocess stand-in that records ``run`` commands and answers ``rc``."""

    def __init__(self, returncode: int) -> None:
        self.returncode = returncode
        self.calls: list[list[str]] = []

    def run(self, cmd: list[str]) -> _FakeSubprocess:
        self.calls.append(cmd)
        return self


def test_compose_pull_missing_file_prints_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing compose.yaml prints the error and returns 1."""
    monkeypatch.setattr(setup_assets, "resolve_setup_asset", lambda _name: None)

    exit_code = setup_compose_pull("docker compose", apply=True)

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "ERROR: compose.yaml not found." in out
    assert "Looked inside the installed package and at the checkout root." in out


def test_compose_pull_dry_run_starts_no_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dry run resolves the file, prints nothing extra, and runs nothing."""
    compose = _write_compose(tmp_path)
    monkeypatch.setattr(setup_assets, "resolve_setup_asset", lambda _name: compose)
    commands = _record_runs(monkeypatch)

    exit_code = setup_compose_pull("docker compose", apply=False)

    assert exit_code == 0
    assert commands == []


def test_compose_pull_asks_when_consent_was_not_collected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no collected consent, the pull asks and runs on agreement."""
    compose = _write_compose(tmp_path)
    monkeypatch.setattr(setup_assets, "resolve_setup_asset", lambda _name: compose)
    questions: list[str] = []

    def fake_confirm(question: str) -> bool:
        questions.append(question)
        return True

    monkeypatch.setattr(setup_stack, "_confirm_fn", lambda: fake_confirm)
    commands = _record_runs(monkeypatch)

    exit_code = setup_compose_pull("docker compose", apply=True, agreed=None)

    assert exit_code == 0
    assert questions == ["Pull the Docker images for the compose stack."]
    assert commands == [["docker", "compose", "-f", str(compose), "pull"]]


def test_compose_pull_declined_starts_no_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A declined consent prints the skip line and runs nothing."""
    compose = _write_compose(tmp_path)
    monkeypatch.setattr(setup_assets, "resolve_setup_asset", lambda _name: compose)
    commands = _record_runs(monkeypatch)

    exit_code = setup_compose_pull("docker compose", apply=True, agreed=False)

    assert exit_code == 0
    assert commands == []
    assert "  Skipped." in capsys.readouterr().out


def test_pull_models_consents_skips_declined_models(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A declined model prints its skip line and starts no download."""
    commands = _record_runs(monkeypatch)
    probed = _patch_tags_probe(monkeypatch, set())
    consents = [(model, False) for model in SETUP_REQUIRED_MODELS]

    exit_code = pull_models_consents(consents)

    assert exit_code == 0
    assert commands == []
    assert probed == []  # Nothing agreed: the tags probe never runs.
    out = capsys.readouterr().out
    for model in SETUP_REQUIRED_MODELS:
        assert f"  Skipped {model}." in out


def test_pull_models_consents_skips_present_models(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A model Ollama already has prints its skip line and starts no download."""
    commands = _record_runs(monkeypatch)
    probed = _patch_tags_probe(monkeypatch, {SETUP_REQUIRED_MODELS[0]})

    exit_code = pull_models_consents([(model, True) for model in SETUP_REQUIRED_MODELS])

    assert exit_code == 0
    assert commands == [["ollama", "pull", SETUP_REQUIRED_MODELS[1]]]
    assert probed == ["http://localhost:11434"]
    out = capsys.readouterr().out
    assert f"  {SETUP_REQUIRED_MODELS[0]} already present — skipped." in out
    assert f"  {SETUP_REQUIRED_MODELS[1]} already present" not in out


def test_pull_models_consents_probes_the_tags_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One /api/tags probe covers every agreed model (issue #634)."""
    commands = _record_runs(monkeypatch)
    probed = _patch_tags_probe(monkeypatch, set())

    exit_code = pull_models_consents([(model, True) for model in SETUP_REQUIRED_MODELS])

    assert exit_code == 0
    assert len(probed) == 1
    assert commands == [["ollama", "pull", model] for model in SETUP_REQUIRED_MODELS]


def test_pull_models_consents_probe_fail_skips_and_prints_two_steps(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ollama installed but not answering: skip the pulls, print the steps.

    Decision E9: the two steps are 'Start Ollama.' and one
    'Then run: corpus-kb models pull <model>' per agreed model. No
    pull runs, so the pull never auto-starts the Ollama app (L8).
    """
    commands = _record_runs(monkeypatch)
    probed = _patch_tags_probe(monkeypatch, None)
    monkeypatch.setattr(setup_pulls_module, "_ollama_installed", lambda: True)

    exit_code = pull_models_consents([(model, True) for model in SETUP_REQUIRED_MODELS])

    assert exit_code == 0
    assert probed == ["http://localhost:11434"]
    assert commands == []  # E9: the pull never starts the app.
    out = capsys.readouterr().out
    steps = "\n".join(
        [
            "  Start Ollama.",
            *(f"  Then run: corpus-kb models pull {model}" for model in SETUP_REQUIRED_MODELS),
        ]
    )
    assert steps in out


def test_pull_models_consents_probe_fail_declined_models_print_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With the probe down and nothing agreed, no steps and no probe run.

    The probe only runs when something is agreed, so an all-declined
    consent list keeps today's quiet skip lines.
    """
    commands = _record_runs(monkeypatch)
    probed = _patch_tags_probe(monkeypatch, None)
    monkeypatch.setattr(setup_pulls_module, "_ollama_installed", lambda: True)

    exit_code = pull_models_consents([(model, False) for model in SETUP_REQUIRED_MODELS])

    assert exit_code == 0
    assert probed == []
    assert commands == []
    out = capsys.readouterr().out
    assert "Start Ollama." not in out


def test_pull_models_consents_probe_fail_mixed_consent_prints_declined_then_steps(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Mixed consent with the probe down: declined lines, then the two steps.

    E9 residue (issue #671): the probe-fail return skipped the loop that
    prints a declined model's line. The declined line prints first, in
    consent order, and no pull runs.
    """
    commands = _record_runs(monkeypatch)
    _patch_tags_probe(monkeypatch, None)
    monkeypatch.setattr(setup_pulls_module, "_ollama_installed", lambda: True)
    declined, agreed = SETUP_REQUIRED_MODELS[0], SETUP_REQUIRED_MODELS[1]

    exit_code = pull_models_consents([(declined, False), (agreed, True)])

    assert exit_code == 0
    assert commands == []
    out = capsys.readouterr().out
    assert out.splitlines() == [
        f"  Skipped {declined}.",
        "  Start Ollama.",
        f"  Then run: corpus-kb models pull {agreed}",
    ]


def test_pull_models_consents_probe_fail_absent_ollama_pulls_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No Ollama binary at all: the pull is attempted and fails honestly.

    The E9 skip covers 'installed but not answering'. Without the
    binary there is nothing to auto-start, so today's honest failure
    stands (the fake run answers 0 here; the failure shape is pinned by
    the failing-run test below).
    """
    commands = _record_runs(monkeypatch)
    _patch_tags_probe(monkeypatch, None)
    monkeypatch.setattr(setup_pulls_module, "_ollama_installed", lambda: False)

    exit_code = pull_models_consents([(SETUP_REQUIRED_MODELS[0], True)])

    assert exit_code == 0
    assert commands == [["ollama", "pull", SETUP_REQUIRED_MODELS[0]]]


def test_pull_models_consents_absent_ollama_failing_pull_fails_honestly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No Ollama binary, failing pull: the exit stays nonzero (today's shape)."""
    _patch_tags_probe(monkeypatch, None)
    monkeypatch.setattr(setup_pulls_module, "_ollama_installed", lambda: False)
    commands: list[list[str]] = []

    def failing_run(cmd: list[str], **_kwargs: object) -> int:
        commands.append(cmd)
        return 1

    monkeypatch.setattr(setup_stack, "_run_cmd", failing_run)

    exit_code = pull_models_consents([(SETUP_REQUIRED_MODELS[0], True)])

    assert exit_code == 1
    assert commands == [["ollama", "pull", SETUP_REQUIRED_MODELS[0]]]
    assert "Start Ollama." not in capsys.readouterr().out


def test_pull_models_consents_pulls_agreed_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each agreed model pulls in order; one failure makes the exit nonzero."""
    commands = _record_runs(monkeypatch)
    _patch_tags_probe(monkeypatch, set())
    consents = [(SETUP_REQUIRED_MODELS[0], True), (SETUP_REQUIRED_MODELS[1], False)]

    assert pull_models_consents(consents) == 0
    assert commands == [["ollama", "pull", SETUP_REQUIRED_MODELS[0]]]

    def failing_run(cmd: list[str], **_kwargs: object) -> int:
        commands.append(cmd)
        return 1

    monkeypatch.setattr(setup_stack, "_run_cmd", failing_run)
    assert pull_models_consents([(SETUP_REQUIRED_MODELS[0], True)]) == 1


def test_collect_model_consents_asks_each_model_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The collector asks one question per required model, in declared order."""
    questions: list[str] = []

    def fake_confirm(question: str) -> bool:
        questions.append(question)
        return len(questions) == 1  # Agree to the first model, decline the rest.

    monkeypatch.setattr(setup_stack, "_confirm_fn", lambda: fake_confirm)

    consents = collect_model_consents()

    assert questions == [f"Pull Ollama model '{model}'." for model in SETUP_REQUIRED_MODELS]
    assert consents == [(model, i == 0) for i, model in enumerate(SETUP_REQUIRED_MODELS)]


def test_setup_pull_models_dry_run_prints_plan(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A dry run prints each pull command and starts no download."""
    commands = _record_runs(monkeypatch)

    exit_code = setup_pull_models(apply=False)

    assert exit_code == 0
    assert commands == []
    out = capsys.readouterr().out
    for model in SETUP_REQUIRED_MODELS:
        assert f"  (dry run) ollama pull {model}" in out


def test_setup_pull_models_asks_when_consents_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no collected consents, each model asks and pulls on agreement."""
    questions: list[str] = []

    def fake_confirm(question: str) -> bool:
        questions.append(question)
        return True

    monkeypatch.setattr(setup_stack, "_confirm_fn", lambda: fake_confirm)
    commands = _record_runs(monkeypatch)
    _patch_tags_probe(monkeypatch, set())

    exit_code = setup_pull_models(apply=True, consents=None)

    assert exit_code == 0
    assert questions == [f"Pull Ollama model '{model}'." for model in SETUP_REQUIRED_MODELS]
    assert commands == [["ollama", "pull", model] for model in SETUP_REQUIRED_MODELS]


@pytest.mark.parametrize(
    ("present", "expected_calls"),
    [
        (set(), [["ollama", "pull", "model-x"]]),  # A missing model still pulls.
        ({"model-x"}, []),  # A present model skips: no download starts.
    ],
)
def test_install_ollama_model_tags_gate(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    present: set[str],
    expected_calls: list[list[str]],
) -> None:
    """The legacy install pull honors the tags gate (issue #634)."""
    questions: list[str] = []

    def fake_confirm(question: str) -> bool:
        questions.append(question)
        return True

    monkeypatch.setattr(setup_stack, "_confirm_fn", lambda: fake_confirm)
    probed = _patch_tags_probe(monkeypatch, present)
    fake_subprocess = _FakeSubprocess(returncode=0)
    monkeypatch.setattr(setup_pulls_module, "subprocess", fake_subprocess)

    exit_code = install_ollama_model("model-x", apply=True)

    assert exit_code == 0
    assert probed == ["http://localhost:11434"]
    assert fake_subprocess.calls == expected_calls
    assert questions == ["Pull Ollama model 'model-x'."]
    out = capsys.readouterr().out
    if present:
        assert "  model-x already present — skipped." in out
    else:
        assert "already present" not in out


def test_install_ollama_model_probe_fail_skips_and_prints_two_steps(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ollama installed but not answering: skip the pull, print the steps."""
    monkeypatch.setattr(setup_pulls_module, "_ollama_installed", lambda: True)

    def fake_confirm(question: str) -> bool:
        return True

    monkeypatch.setattr(setup_stack, "_confirm_fn", lambda: fake_confirm)
    _patch_tags_probe(monkeypatch, None)
    fake_subprocess = _FakeSubprocess(returncode=3)
    monkeypatch.setattr(setup_pulls_module, "subprocess", fake_subprocess)

    exit_code = install_ollama_model("model-x", apply=True)

    assert exit_code == 0
    assert fake_subprocess.calls == []  # E9: the pull never starts the app.
    out = capsys.readouterr().out
    assert out.splitlines()[-2:] == [
        "  Start Ollama.",
        "  Then run: corpus-kb models pull model-x",
    ]


def test_install_ollama_model_probe_fail_absent_ollama_still_pulls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No Ollama binary: the pull is attempted and its failure propagates."""

    def fake_confirm(question: str) -> bool:
        return True

    monkeypatch.setattr(setup_stack, "_confirm_fn", lambda: fake_confirm)
    _patch_tags_probe(monkeypatch, None)
    monkeypatch.setattr(setup_pulls_module, "_ollama_installed", lambda: False)
    fake_subprocess = _FakeSubprocess(returncode=3)
    monkeypatch.setattr(setup_pulls_module, "subprocess", fake_subprocess)

    exit_code = install_ollama_model("model-x", apply=True)

    assert exit_code == 3
    assert fake_subprocess.calls == [["ollama", "pull", "model-x"]]
