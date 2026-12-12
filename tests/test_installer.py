"""Tests for the full-stack installer (doctor and setup commands)."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import time
from collections.abc import Iterator
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

# Make the corpus_kb package importable from the repo source tree.
_REPO_SRC = Path(__file__).parent.parent / "src"
if str(_REPO_SRC) not in sys.path:
    sys.path.insert(0, str(_REPO_SRC))

from corpus_kb._setup import install as install_module  # noqa: E402
from corpus_kb._setup import setup_assets as setup_assets_module  # noqa: E402
from corpus_kb._setup import setup_common as setup_common_module  # noqa: E402
from corpus_kb._setup import setup_stack as setup_stack_module  # noqa: E402
from corpus_kb.config import load_config as runtime_load_config  # noqa: E402

# The pull bodies moved into the capability table (moving-parts F1);
# the patch module follows them so this seam stays the one place.
from corpus_kb.registry.capabilities import provisions as setup_pulls_module  # noqa: E402


def _minimal_config(data_dir: Path | None = None) -> dict:
    """Return a config dict with an optional installer data_dir override."""
    cfg: dict = {"installer": {}}
    if data_dir is not None:
        cfg["installer"]["data_dir"] = str(data_dir)
    return cfg


@pytest.mark.asyncio
async def test_doctor_cpu_only() -> None:
    """A low-RAM, no-GPU machine is recommended the minimal profile.

    The database probe is patched unreachable, so the doctor exits 3
    (issue #348: only an unreachable database flips the exit code). The
    profile advice still prints.
    """
    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install_module.psutil, "virtual_memory", return_value=_Mem(total=4 * 1024**3)),
        patch.object(install_module.psutil, "cpu_count", return_value=2),
        patch.object(install_module, "_detect_gpu_vram_gb", return_value=(0.0, False)),
        patch.object(install_module, "check_postgres", return_value=(False, "no server")),
        patch.object(install_module, "check_ollama", return_value=(False, "no server")),
    ):
        result = await install_module.doctor_cmd({"installer": {}})
        assert result == 3

    output = stdout_capture.getvalue()
    assert "Profile:      minimal" in output
    assert "corpus-kb models pull embedding" in output


def _host_has_gpu() -> bool:
    """The real host GPU probe (never raises; False when no NVIDIA GPU)."""
    return bool(install_module._detect_gpu_vram_gb()[1])


@pytest.mark.skipif(
    not _host_has_gpu(),
    reason="the performance-profile path is only exercised on a GPU host (issue #532)",
)
@pytest.mark.asyncio
async def test_doctor_gpu_detected() -> None:
    """A high-RAM machine with 8GB VRAM is recommended the performance profile."""
    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(
            install_module.psutil, "virtual_memory", return_value=_Mem(total=32 * 1024**3)
        ),
        patch.object(install_module.psutil, "cpu_count", return_value=16),
        patch.object(install_module, "_detect_gpu_vram_gb", return_value=(8.0, True)),
        patch.object(install_module, "check_postgres", return_value=(True, "PostgreSQL 17")),
        patch.object(install_module, "check_ollama", return_value=(True, "status 200")),
    ):
        result = await install_module.doctor_cmd(
            {
                "installer": {
                    "profiles": {
                        "performance": {
                            "ram_gb_max": 999,
                            "vram_gb_max": 8,
                            "model": "qwen3-embedding:8b-q8_0",
                            "llm": "qwen3:14b",
                        }
                    }
                }
            }
        )
        assert result == 0

    output = stdout_capture.getvalue()
    assert "Profile:      performance" in output
    assert "ollama pull qwen3-embedding:8b-q8_0" in output


class _Mem:
    """Tiny psutil virtual_memory stub."""

    def __init__(self, total: int) -> None:
        self.total = total


def _doctor_patches(
    stdout_capture: StringIO,
    extensions: dict[str, tuple[bool, str]] | None,
) -> tuple:
    """Common patch stack for doctor extension tests (no live services)."""
    return (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install_module.psutil, "virtual_memory", return_value=_Mem(total=4 * 1024**3)),
        patch.object(install_module.psutil, "cpu_count", return_value=2),
        patch.object(install_module, "_detect_gpu_vram_gb", return_value=(0.0, False)),
        patch.object(install_module, "check_ollama", return_value=(False, "no server")),
        patch.object(install_module, "check_extensions", return_value=extensions),
    )


@pytest.mark.asyncio
async def test_doctor_reports_extensions_installed() -> None:
    """Doctor prints AGE + pgml with versions when both extensions are installed."""
    stdout_capture = StringIO()
    patches = _doctor_patches(stdout_capture, {"age": (True, "1.5.0"), "pgml": (True, "2.10.0")})
    config = {
        "installer": {},
        # The AGE/pgml report needs the postgres backend explicitly
        # (the shipped default is duckdb, W1-c).
        "database": {"backend": "postgres", "connection_string": "postgresql://fake/db"},
    }
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patch.object(install_module, "check_postgres", return_value=(True, "PostgreSQL 17")),
    ):
        result = await install_module.doctor_cmd(config)
        assert result == 0

    output = stdout_capture.getvalue().lower()
    assert "age" in output and "1.5.0" in output
    assert "pgml" in output and "2.10.0" in output


@pytest.mark.asyncio
async def test_doctor_reports_extensions_missing_with_remediation() -> None:
    """Absent extensions are reported MISSING with a remediation hint, never OK."""
    stdout_capture = StringIO()
    patches = _doctor_patches(stdout_capture, {"age": (False, ""), "pgml": (False, "")})
    config = {
        "installer": {},
        # The AGE/pgml report needs the postgres backend explicitly
        # (the shipped default is duckdb, W1-c).
        "database": {"backend": "postgres", "connection_string": "postgresql://fake/db"},
    }
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patch.object(install_module, "check_postgres", return_value=(True, "PostgreSQL 17")),
    ):
        result = await install_module.doctor_cmd(config)
        assert result == 0

    output = stdout_capture.getvalue()
    lowered = output.lower()
    assert "missing" in lowered
    assert "age" in lowered and "pgml" in lowered
    assert "docker" in lowered  # remediation hint points at the compose stack


@pytest.mark.asyncio
async def test_doctor_extensions_unknown_when_postgres_unreachable() -> None:
    """Unreachable Postgres => extensions UNKNOWN, never reported OK.

    Issue #348: the unreachable database makes the doctor exit 3.
    """
    stdout_capture = StringIO()
    patches = _doctor_patches(stdout_capture, None)
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patch.object(install_module, "check_postgres", return_value=(False, "no server")),
    ):
        result = await install_module.doctor_cmd({"installer": {}})
        assert result == 3

    output = stdout_capture.getvalue()
    lowered = output.lower()
    assert "unknown" in lowered
    age_lines = [
        line for line in output.splitlines() if "age" in line.lower() or "pgml" in line.lower()
    ]
    assert age_lines, "doctor must still print extension status lines"
    assert not any("OK" in line for line in age_lines)


def test_install_extension_packages_windows_errors_clearly() -> None:
    """On Windows, extension install points at docker-compose and returns non-zero."""
    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install_module.platform, "system", return_value="Windows"),
    ):
        rc = install_module.install_extension_packages(apply=True)

    assert rc != 0
    output = stdout_capture.getvalue().lower()
    assert "age" in output and "pgml" in output
    assert "docker" in output


def test_load_install_state_returns_fresh_when_missing(tmp_path: Path) -> None:
    """Loading state from a non-existent data dir returns an empty checkpoint."""
    config = _minimal_config(tmp_path)
    state = install_module.load_install_state(config)
    assert state["version"] == install_module.INSTALL_STATE_VERSION
    assert state["completed"] == []
    assert state["last_run"] is None


def test_save_and_load_install_state_round_trip(tmp_path: Path) -> None:
    """Persisted state can be re-loaded intact."""
    config = _minimal_config(tmp_path)
    state = install_module.load_install_state(config)
    state["completed"] = ["compose", "python"]
    install_module.save_install_state(state, config)

    loaded = install_module.load_install_state(config)
    assert loaded["completed"] == ["compose", "python"]
    assert loaded["last_run"] is not None


def test_reset_install_state_removes_file(tmp_path: Path) -> None:
    """reset_install_state deletes the persisted checkpoint."""
    config = _minimal_config(tmp_path)
    state = install_module.load_install_state(config)
    state["completed"] = ["compose"]
    install_module.save_install_state(state, config)
    assert install_module._install_state_path(config).exists()

    install_module.reset_install_state(config)
    assert not install_module._install_state_path(config).exists()


@pytest.mark.asyncio
async def test_setup_dry_run_does_not_write_state(tmp_path: Path) -> None:
    """A dry run inspects the existing state but does not create one."""
    config = _minimal_config(tmp_path)
    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install_module, "detect_profile", return_value=_minimal_profile()),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=True, fresh=False, backend="postgres"
        )
        assert result == 0

    assert not install_module._install_state_path(config).exists()
    output = stdout_capture.getvalue()
    assert "Dry run" in output or "dry run" in output.lower()


@pytest.mark.asyncio
async def test_setup_fresh_resets_state_and_runs_all_phases(tmp_path: Path) -> None:
    """--fresh clears any existing checkpoint and executes every phase."""
    config = _minimal_config(tmp_path)
    state = install_module.load_install_state(config)
    state["completed"] = ["compose", "python", "database"]
    install_module.save_install_state(state, config)

    calls: list[str] = []
    with (
        _phase_mocks(calls),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, backend="postgres"
        )

    assert result == 0
    assert install_module._install_state_path(config).exists()
    loaded = install_module.load_install_state(config)
    assert loaded["completed"] == list(install_module.INSTALL_PHASES)
    # The pull pair records from two threads, so only membership plus the
    # sequential tail order are asserted here.
    assert set(calls) == set(install_module.INSTALL_PHASES)
    tail = [c for c in calls if c not in ("pull", "models")]
    assert tail == ["compose", "python", "database", "extensions", "weights", "config"]


@pytest.mark.asyncio
async def test_setup_resume_skips_completed_phases(tmp_path: Path) -> None:
    """A normal run skips phases already recorded in the checkpoint."""
    config = _minimal_config(tmp_path)
    state = install_module.load_install_state(config)
    state["completed"] = ["pull", "compose", "python", "database", "extensions"]
    install_module.save_install_state(state, config)

    calls: list[str] = []
    with (
        _phase_mocks(calls),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=False, backend="postgres"
        )

    assert result == 0
    assert calls == ["models", "weights", "config"]
    loaded = install_module.load_install_state(config)
    # A resumed run keeps the historical completion order; membership must
    # still cover every phase.
    assert set(loaded["completed"]) == set(install_module.INSTALL_PHASES)
    assert loaded["completed"][:5] == ["pull", "compose", "python", "database", "extensions"]


@pytest.mark.asyncio
async def test_setup_resume_models_done_pulls_images(tmp_path: Path) -> None:
    """A checkpoint with models done still pulls images, then the rest in order."""
    config = _minimal_config(tmp_path)
    state = install_module.load_install_state(config)
    state["completed"] = ["models"]
    install_module.save_install_state(state, config)

    calls: list[str] = []
    with (
        _phase_mocks(calls),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=False, backend="postgres"
        )

    assert result == 0
    assert "pull" in calls
    assert "models" not in calls
    tail = [c for c in calls if c not in ("pull", "models")]
    assert tail == ["compose", "python", "database", "extensions", "weights", "config"]


@pytest.mark.asyncio
async def test_setup_dry_run_shows_resume_status(tmp_path: Path) -> None:
    """Dry run reports which phases are already completed."""
    config = _minimal_config(tmp_path)
    state = install_module.load_install_state(config)
    state["completed"] = ["compose", "python"]
    install_module.save_install_state(state, config)

    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install_module, "detect_profile", return_value=_minimal_profile()),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=True, fresh=False, backend="postgres"
        )
        assert result == 0

    output = stdout_capture.getvalue()
    assert "Checkpoint: 2/8 phases completed" in output
    assert "Completed: compose, python" in output


def _minimal_profile() -> dict:
    """Return a stub profile dict for setup_cmd tests."""
    return {
        "profile": "minimal",
        "ram_gb": 4.0,
        "vram_gb": 0.0,
        "cpu_cores": 2,
        "os": "Windows",
        "python": "3.11.0",
    }


@contextlib.contextmanager
def _phase_mocks(
    calls: list[str], *, patch_verify: bool = True, pull_rc: int = 0
) -> Iterator[None]:
    """Patch every setup phase so tests run without Docker/Ollama/Postgres.

    By default the image-signature verification helper is also patched out so
    tests do not require cosign. Set patch_verify=False to exercise the real
    verification logic. pull_rc sets the compose-pull phase's exit code.
    """
    with contextlib.ExitStack() as stack:
        if patch_verify:
            stack.enter_context(
                patch.object(install_module, "_verify_postgres_image", return_value=None)
            )
        stack.enter_context(
            patch.object(
                install_module,
                "setup_compose_pull",
                side_effect=lambda *_args, **_kw: (_record(calls, "pull"), pull_rc)[1],
            )
        )
        stack.enter_context(
            patch.object(
                install_module,
                "setup_start_compose",
                side_effect=lambda *_args, **_kw: (_record(calls, "compose"), 0)[1],
            )
        )
        stack.enter_context(
            patch.object(
                install_module,
                "install_python_deps",
                side_effect=lambda *_args, **_kw: (_record(calls, "python"), 0)[1],
            )
        )
        stack.enter_context(
            patch.object(
                install_module,
                "install_database",
                side_effect=lambda *_args, **_kw: (_record(calls, "database"), 0)[1],
            )
        )
        stack.enter_context(
            patch.object(
                install_module,
                "setup_verify_extensions",
                side_effect=lambda *_args, **_kw: (_record(calls, "extensions"), 0)[1],
            )
        )
        stack.enter_context(
            patch.object(
                install_module,
                "setup_pull_models",
                side_effect=lambda *_args, **_kw: (_record(calls, "models"), 0)[1],
            )
        )
        stack.enter_context(
            patch.object(
                install_module,
                "setup_pull_weights",
                side_effect=lambda *_args, **_kw: (_record(calls, "weights"), 0)[1],
            )
        )
        stack.enter_context(
            patch.object(
                install_module,
                "setup_update_config",
                side_effect=lambda *_args, **_kw: (_record(calls, "config"), 0)[1],
            )
        )
        stack.enter_context(patch.object(install_module, "confirm", return_value=True))
        stack.enter_context(patch.object(install_module, "print_next_steps"))
        yield


def _record(calls: list[str], phase: str) -> None:
    """Record that a phase was executed."""
    calls.append(phase)


@pytest.mark.asyncio
async def test_setup_runs_compose_pull_and_ollama_pulls(tmp_path: Path) -> None:
    """The pull phase runs docker compose pull plus each required ollama pull."""
    config = _minimal_config(tmp_path)
    # The installer resolves compose.yaml through the setup-asset resolver
    # (package data first, checkout fallback) — same seam as compose up.
    compose_fixture = tmp_path / "compose.yaml"
    compose_fixture.write_text("services: {}\n", encoding="utf-8")
    cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> int:
        cmds.append(cmd)
        return 0

    with (
        patch.object(install_module, "_verify_postgres_image", return_value=None),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
        patch.object(install_module, "confirm", return_value=True),
        patch.object(install_module, "print_next_steps"),
        patch.object(install_module, "install_python_deps", return_value=0),
        patch.object(install_module, "install_database", return_value=0),
        patch.object(install_module, "setup_verify_extensions", return_value=0),
        patch.object(install_module, "setup_pull_weights", return_value=0),
        patch.object(install_module, "setup_update_config", return_value=0),
        patch.object(setup_assets_module, "resolve_setup_asset", return_value=compose_fixture),
        patch.object(setup_stack_module, "_run_cmd", side_effect=fake_run),
        patch.object(setup_common_module, "ollama_present_models", return_value=set()),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, backend="postgres"
        )

    assert result == 0
    assert any(cmd[:2] == ["docker", "compose"] and cmd[-1] == "pull" for cmd in cmds)
    ollama = [cmd[2] for cmd in cmds if cmd[:2] == ["ollama", "pull"]]
    assert ollama == list(install_module.SETUP_REQUIRED_MODELS)
    loaded = install_module.load_install_state(config)
    assert loaded["completed"] == list(install_module.INSTALL_PHASES)


@pytest.mark.asyncio
async def test_setup_pull_section_reports_before_models(tmp_path: Path) -> None:
    """The pull section prints before the models section even when models end first."""
    config = _minimal_config(tmp_path)

    def slow_pull(*_args: Any, **_kwargs: Any) -> int:
        time.sleep(0.2)
        print("PULL SECTION MARKER")
        return 0

    def fast_models(*_args: Any, **_kwargs: Any) -> int:
        print("MODELS SECTION MARKER")
        return 0

    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install_module, "_verify_postgres_image", return_value=None),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
        patch.object(install_module, "confirm", return_value=True),
        patch.object(install_module, "print_next_steps"),
        patch.object(install_module, "install_python_deps", return_value=0),
        patch.object(install_module, "install_database", return_value=0),
        patch.object(install_module, "setup_verify_extensions", return_value=0),
        patch.object(install_module, "setup_pull_weights", return_value=0),
        patch.object(install_module, "setup_update_config", return_value=0),
        patch.object(install_module, "setup_start_compose", return_value=0),
        patch.object(install_module, "setup_compose_pull", side_effect=slow_pull),
        patch.object(install_module, "setup_pull_models", side_effect=fast_models),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, backend="postgres"
        )

    assert result == 0
    output = stdout_capture.getvalue()
    assert output.index("PULL SECTION MARKER") < output.index("MODELS SECTION MARKER")


@pytest.mark.asyncio
async def test_setup_without_docker_suggests_duckdb_backend(tmp_path: Path) -> None:
    """When Docker is missing, setup names the no-Docker duckdb path."""
    config = _minimal_config(tmp_path)
    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install_module, "_find_compose_command", return_value=None),
        patch.object(install_module, "confirm", return_value=True),
        patch.object(install_module, "print_next_steps"),
        patch.object(install_module, "install_python_deps", return_value=0),
        patch.object(install_module, "install_database", return_value=0),
        patch.object(install_module, "setup_verify_extensions", return_value=0),
        patch.object(install_module, "setup_pull_weights", return_value=0),
        patch.object(install_module, "setup_update_config", return_value=0),
        patch.object(install_module, "setup_pull_models", return_value=0),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, backend="postgres"
        )

    assert result == 0
    output = stdout_capture.getvalue()
    assert "Install Docker, then re-run setup." in output
    assert "corpus-kb setup --backend duckdb" in output
    loaded = install_module.load_install_state(config)
    assert "pull" not in loaded["completed"]
    assert "models" in loaded["completed"]


@pytest.mark.asyncio
async def test_setup_build_local_skips_image_pull(tmp_path: Path) -> None:
    """--build-local never runs the registry pull (the image builds locally)."""
    config = _minimal_config(tmp_path)
    calls: list[str] = []
    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        _phase_mocks(calls),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, build_local=True, backend="postgres"
        )

    assert result == 0
    assert "pull" not in calls
    assert "models" in calls
    loaded = install_module.load_install_state(config)
    assert "pull" not in loaded["completed"]
    assert "builds at compose up" in stdout_capture.getvalue()


@pytest.mark.asyncio
async def test_setup_pull_failure_is_not_fatal(tmp_path: Path) -> None:
    """A failed image pull keeps the run going and stays out of the checkpoint."""
    config = _minimal_config(tmp_path)
    calls: list[str] = []
    with (
        _phase_mocks(calls, pull_rc=1),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, backend="postgres"
        )

    assert result != 0
    assert "compose" in calls
    assert "models" in calls
    loaded = install_module.load_install_state(config)
    assert "pull" not in loaded["completed"]


def _cosign_run_stub(calls: list[list[str]]) -> type:
    """Return a fake subprocess.run that records cosinv invocations as successful."""

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    return _fake_run


@pytest.mark.asyncio
async def test_setup_verifies_image_by_default(tmp_path: Path) -> None:
    """By default setup runs cosign verify against the configured postgres image."""
    config = _minimal_config(tmp_path)
    config["installer"]["postgres_image"] = "ghcr.io/moliver28/corpus-kb-postgres:test"
    config["installer"]["verify_image_signature"] = True

    calls: list[str] = []
    cosign_calls: list[list[str]] = []
    with (
        _phase_mocks(calls, patch_verify=False),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
        patch.object(install_module.shutil, "which", return_value="/usr/bin/cosign"),
        patch.object(install_module.subprocess, "run", side_effect=_cosign_run_stub(cosign_calls)),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, backend="postgres"
        )

    assert result == 0
    assert any(
        cmd[:4]
        == [
            "cosign",
            "verify",
            "--certificate-identity-regexp",
            r"^https://github\.com/moliver28/corpus-kb/",
        ]
        and cmd[4] == "ghcr.io/moliver28/corpus-kb-postgres:test"
        for cmd in cosign_calls
    )


@pytest.mark.asyncio
async def test_setup_skips_image_verify_via_config(tmp_path: Path) -> None:
    """Config installer.verify_image_signature: false disables cosign verification."""
    config = _minimal_config(tmp_path)
    config["installer"]["verify_image_signature"] = False

    calls: list[str] = []
    cosign_calls: list[list[str]] = []
    with (
        _phase_mocks(calls, patch_verify=False),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
        patch.object(install_module.shutil, "which", return_value="/usr/bin/cosign"),
        patch.object(install_module.subprocess, "run", side_effect=_cosign_run_stub(cosign_calls)),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, backend="postgres"
        )

    assert result == 0
    assert not cosign_calls


@pytest.mark.asyncio
async def test_setup_skips_image_verify_via_cli_flag(tmp_path: Path) -> None:
    """--skip-image-verify disables cosign verification regardless of config."""
    config = _minimal_config(tmp_path)
    config["installer"]["verify_image_signature"] = True

    calls: list[str] = []
    cosign_calls: list[list[str]] = []
    with (
        _phase_mocks(calls, patch_verify=False),
        patch.object(install_module, "_find_compose_command", return_value="docker compose"),
        patch.object(install_module.shutil, "which", return_value="/usr/bin/cosign"),
        patch.object(install_module.subprocess, "run", side_effect=_cosign_run_stub(cosign_calls)),
    ):
        result = await install_module.setup_cmd(
            config, dry_run=False, fresh=True, skip_image_verify=True, backend="postgres"
        )

    assert result == 0
    assert not cosign_calls


def test_verify_postgres_image_failed_verification_errors_clearly() -> None:
    """_verify_postgres_image raises a clear error when cosign verify fails."""
    with (
        patch.object(install_module.shutil, "which", return_value="/usr/bin/cosign"),
        patch.object(
            install_module.subprocess,
            "run",
            side_effect=subprocess.CalledProcessError(1, ["cosign", "verify"]),
        ),
        pytest.raises(RuntimeError, match="signature verification failed"),
    ):
        install_module._verify_postgres_image(
            "ghcr.io/moliver28/corpus-kb-postgres:0.1.0-pg17",
            skip_verify=False,
        )


def test_verify_postgres_image_skip_verify_returns_early() -> None:
    """_verify_postgres_image is a no-op when skip_verify is True."""
    with patch.object(install_module.subprocess, "run") as mock_run:
        install_module._verify_postgres_image(
            "ghcr.io/moliver28/corpus-kb-postgres:0.1.0-pg17",
            skip_verify=True,
        )
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_check_postgres_dead_port_reports_a_reason() -> None:
    """An unreachable Postgres never reports an empty message (doctor parens).

    asyncpg's own connect timeout raises ``TimeoutError`` whose ``str()``
    is empty; the probe must still name the target so the doctor line
    reads ``UNREACHABLE (<reason>)`` and never ``UNREACHABLE ()``.
    """
    from corpus_kb._setup.setup_steps import check_postgres

    ok, msg = await check_postgres("postgresql://corpus_user:secret@localhost:54390/corpus_kb")
    assert ok is False
    assert msg, "an unreachable Postgres must report a reason"
    assert "localhost" in msg
    # Credentials from the DSN never leak into the message.
    assert "corpus_user" not in msg
    assert "secret" not in msg


# --- Pull-flow branch tests (close-out diff-coverage gate) -----------------


def _plan(**overrides: Any) -> Any:
    """A _SetupPlan whose fields each branch test can override."""
    from corpus_kb._setup.install import _SetupPlan

    defaults: dict[str, Any] = {
        "state": {"completed": []},
        "completed": [],
        "conn_str": "postgresql://u:p@localhost:5433/db",
        "profile": "mid",
        "recommended_model": "m",
        "compose_cmd": None,
        "postgres_image": "ghcr.io/moliver28/corpus-kb-postgres:0.1.0-pg17",
        "skip_image_verify": False,
    }
    defaults.update(overrides)
    return _SetupPlan(**defaults)


def test_stage_router_passthrough_write_and_flush() -> None:
    """Routes cover worker threads only: the main thread passes through."""
    from io import StringIO as _StringIO

    from corpus_kb._setup.setup_pull_pair import _StageRouter

    passthrough = _StringIO()
    router = _StageRouter({}, passthrough)
    written = router.write("main line\n")
    router.flush()
    assert written == len("main line\n")
    assert passthrough.getvalue() == "main line\n"


def test_verify_image_before_pulls_stops_on_cosign_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failed signature check stops setup before any download starts."""
    plan = _plan(compose_cmd="docker compose")
    with patch.object(
        install_module, "_verify_postgres_image", side_effect=RuntimeError("cosign missing")
    ):
        ok = install_module._verify_image_before_pulls(plan, build_local=False)
    assert ok is False
    assert "[Step 1/6] ERROR: cosign missing" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_run_setup_phases_reports_a_fatal_image_verify_failure() -> None:
    """The fatal flag stops the phase loop after a failed signature check."""
    plan = _plan(compose_cmd="docker compose")
    config: dict[str, Any] = {"installer": {}}
    with patch.object(
        install_module, "_verify_postgres_image", side_effect=RuntimeError("no cosign")
    ):
        exit_code, fatal = await install_module._run_setup_phases(plan, config, build_local=False)
    assert (exit_code, fatal) == (1, True)


def test_run_pull_pair_reports_a_failing_stage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A stage that raises still joins the report and returns nonzero."""
    plan = _plan()
    config: dict[str, Any] = {"installer": {}}
    with (
        patch.object(install_module, "collect_model_consents", return_value=[("m", True)]),
        patch.object(install_module, "setup_pull_models", side_effect=RuntimeError("boom")),
    ):
        exit_code = install_module._run_pull_pair(plan, config, build_local=True)
    assert exit_code == 1
    assert "the model pull failed: boom" in capsys.readouterr().out


def test_setup_compose_pull_missing_compose_file_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Without the compose file in any layout, the pull reports the miss."""
    with patch.object(setup_assets_module, "resolve_setup_asset", return_value=None):
        rc = install_module.setup_compose_pull("docker compose", True)
    assert rc == 1
    assert "compose.yaml not found" in capsys.readouterr().out


def test_setup_compose_pull_dry_run_returns_zero() -> None:
    """apply=False keeps the pull a no-op even with the file found."""
    rc = install_module.setup_compose_pull("docker compose", apply=False)
    assert rc == 0


def test_setup_compose_pull_asks_when_consent_is_none() -> None:
    """agreed=None asks on the calling thread, then runs the pull."""
    from corpus_kb._setup import setup_stack

    with (
        patch.object(setup_stack, "_confirm_fn", return_value=lambda _prompt: True),
        patch.object(setup_stack, "_run_cmd", return_value=0) as run,
    ):
        rc = install_module.setup_compose_pull("docker compose", True, agreed=None)
    assert rc == 0
    run.assert_called_once()


def test_setup_compose_pull_declined_prints_skip(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A declined pull prints its skip line and returns zero."""
    rc = install_module.setup_compose_pull("docker compose", True, agreed=False)
    assert rc == 0
    assert "Skipped." in capsys.readouterr().out


def test_collect_model_consents_asks_per_model() -> None:
    """Consents arrive in declared order, one prompt per required model."""
    from corpus_kb._setup import setup_stack

    asks: list[str] = []

    def fake_ask(prompt: str) -> bool:
        asks.append(prompt)
        return True

    with patch.object(setup_stack, "_confirm_fn", return_value=fake_ask):
        consents = install_module.collect_model_consents()
    assert consents == [(m, True) for m in install_module.SETUP_REQUIRED_MODELS]
    assert len(asks) == len(install_module.SETUP_REQUIRED_MODELS)


def test_pull_models_consents_skips_declined_models(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A declined model prints its skip line and pulls nothing."""
    from corpus_kb._setup.setup_pulls import pull_models_consents

    rc = pull_models_consents([("model-x", False)])
    assert rc == 0
    assert "Skipped model-x." in capsys.readouterr().out


def test_pull_models_consents_pulls_agreed_models() -> None:
    """An agreed model runs one bounded ollama pull."""
    from corpus_kb._setup import setup_common, setup_stack
    from corpus_kb._setup.setup_pulls import pull_models_consents

    with (
        patch.object(setup_common, "ollama_present_models", return_value=set()),
        patch.object(setup_stack, "_run_cmd", return_value=0) as run,
    ):
        rc = pull_models_consents([("model-x", True)])
    assert rc == 0
    run.assert_called_once_with(["ollama", "pull", "model-x"], timeout=600)


def test_install_ollama_model_skips_present_model(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The re-exported install pull honors the tags gate (issue #634)."""
    from corpus_kb._setup import setup_common

    with (
        patch.object(install_module, "confirm", return_value=True),
        patch.object(setup_common, "embedding_base_url", return_value="http://localhost:11434"),
        patch.object(setup_common, "ollama_present_models", return_value={"model-x"}),
        patch.object(setup_pulls_module, "subprocess") as fake_subprocess,
    ):
        rc = install_module.install_ollama_model("model-x", True)

    assert rc == 0
    fake_subprocess.run.assert_not_called()
    assert "  model-x already present — skipped." in capsys.readouterr().out


def test_setup_start_compose_missing_compose_file_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Without the compose file in any layout, stack start reports it."""
    with patch.object(setup_assets_module, "resolve_setup_asset", return_value=None):
        rc = install_module.setup_start_compose("docker compose", apply=True)
    assert rc == 1
    assert "compose.yaml not found" in capsys.readouterr().out


def test_setup_start_compose_missing_build_local_file_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing build-local overlay stops stack start with the miss."""
    compose = Path("compose.yaml")

    def fake_resolve(name: str) -> Path | None:
        return compose if name == setup_assets_module.COMPOSE_FILE else None

    with patch.object(setup_assets_module, "resolve_setup_asset", side_effect=fake_resolve):
        rc = install_module.setup_start_compose("docker compose", apply=True, build_local=True)
    assert rc == 1
    assert "compose.build-local.yaml not found" in capsys.readouterr().out


def test_stage_router_routes_write_and_flush_for_workers() -> None:
    """A registered worker thread's writes and flushes stay in its buffer."""
    import threading as _threading
    from io import StringIO as _StringIO

    from corpus_kb._setup.setup_pull_pair import _StageRouter

    sink = _StringIO()
    passthrough = _StringIO()
    router = _StageRouter({_threading.get_ident(): sink}, passthrough)
    router.write("worker line\n")
    router.flush()
    assert sink.getvalue() == "worker line\n"
    assert passthrough.getvalue() == ""


def test_install_load_config_is_config_first(monkeypatch: Any, tmp_path: Path) -> None:
    """The installer reads config.yaml as-is: env vars must not override it.

    Pins one half of the deliberate loader divergence (review F-1): setup
    reads and writes the docker-compose targets recorded in the YAML even
    when the shell exports another CORPUS_KB_DATABASE_URL.
    """
    (tmp_path / "config.yaml").write_text(
        "database:\n  connection_string: postgresql://from-yaml\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", "postgresql://from-env")
    config = install_module.load_config()
    assert config["database"]["connection_string"] == "postgresql://from-yaml"


def test_runtime_load_config_is_env_first(monkeypatch: Any, tmp_path: Path) -> None:
    """The runtime loader merges CORPUS_KB_* env vars over the YAML values.

    Pins the other half of the divergence: the same YAML and env var run
    through corpus_kb.config.load_config resolve to the env value.
    """
    (tmp_path / "config.yaml").write_text(
        "database:\n  connection_string: postgresql://from-yaml\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CORPUS_KB_CONFIG", raising=False)
    monkeypatch.delenv("CORPUS_KB_CONFIG_OVERLAY", raising=False)
    monkeypatch.setenv("CORPUS_KB_DATABASE_URL", "postgresql://from-env")
    config = runtime_load_config()
    assert config["database"]["connection_string"] == "postgresql://from-env"


# ---------------------------------------------------------------------------
# cosign auto-skip (perf program W1-a item 2)
# ---------------------------------------------------------------------------


def test_verify_postgres_image_warns_and_continues_without_cosign(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """cosign absent + verification on: one loud warning, then continue."""
    monkeypatch.setattr(install_module.shutil, "which", lambda name: None)
    runs: list[list[str]] = []
    monkeypatch.setattr(
        install_module.subprocess,
        "run",
        lambda cmd, **kw: runs.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )
    install_module._verify_postgres_image("ghcr.io/moliver28/corpus-kb-postgres:test", False)
    text = capsys.readouterr().out
    assert "WARNING" in text
    assert "cosign not found" in text
    assert "verify_image_signature" in text
    assert not runs  # no cosign invocation was attempted


# ---------------------------------------------------------------------------
# Layout-aware dependency install (perf program W1-a item 3)
# ---------------------------------------------------------------------------


def _run_deps_capture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def _fake_run(args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        captured["cwd"] = cwd
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr("corpus_kb._setup.deps_install.subprocess.run", _fake_run)
    return captured


def test_install_python_deps_default_is_plain_package_in_clone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Clone + no --with-dev: non-editable `pip install .` at the checkout root."""
    from corpus_kb._setup.deps_install import install_python_deps

    monkeypatch.setattr(
        "corpus_kb._setup.deps_install._pip_module_available", lambda: True
    )
    monkeypatch.setattr("corpus_kb.install_layout.is_clone_layout", lambda: True)
    monkeypatch.setattr("corpus_kb.install_layout.extra_install_cwd", lambda: str(tmp_path))
    captured = _run_deps_capture(monkeypatch)
    assert install_python_deps() == 0
    assert captured["args"] == [sys.executable, "-m", "pip", "install", "."]
    assert captured["cwd"] == str(tmp_path)
    out = capsys.readouterr().out
    assert "[Step 2/6] Installing Python dependencies: pip install ." in out
    assert "install ...." not in out


def test_install_python_deps_with_dev_restores_editable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Clone + --with-dev: the historical editable dev install."""
    from corpus_kb._setup.deps_install import install_python_deps

    monkeypatch.setattr(
        "corpus_kb._setup.deps_install._pip_module_available", lambda: True
    )
    monkeypatch.setattr("corpus_kb.install_layout.is_clone_layout", lambda: True)
    monkeypatch.setattr("corpus_kb.install_layout.extra_install_cwd", lambda: str(tmp_path))
    captured = _run_deps_capture(monkeypatch)
    assert install_python_deps(with_dev=True) == 0
    assert captured["args"] == [sys.executable, "-m", "pip", "install", "-e", ".[dev]"]
    assert captured["cwd"] == str(tmp_path)
    assert 'pip install -e ".[dev]"' in capsys.readouterr().out


def test_install_python_deps_default_package_form_when_installed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Installed layout: `pip install corpus-kb`, no working directory."""
    from corpus_kb._setup.deps_install import install_python_deps

    monkeypatch.setattr(
        "corpus_kb._setup.deps_install._pip_module_available", lambda: True
    )
    monkeypatch.setattr("corpus_kb.install_layout.is_clone_layout", lambda: False)
    monkeypatch.setattr("corpus_kb.install_layout.extra_install_cwd", lambda: None)
    captured = _run_deps_capture(monkeypatch)
    assert install_python_deps() == 0
    assert captured["args"] == [sys.executable, "-m", "pip", "install", "corpus-kb"]
    assert captured["cwd"] is None
    out = capsys.readouterr().out
    assert "[Step 2/6] Installing Python dependencies: pip install corpus-kb" in out


def test_install_python_deps_uv_fallback_when_pip_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No pip module + uv on PATH: the same target runs through `uv pip`."""
    from corpus_kb._setup.deps_install import install_python_deps

    monkeypatch.setattr(
        "corpus_kb._setup.deps_install._pip_module_available", lambda: False
    )
    monkeypatch.setattr(
        "corpus_kb._setup.deps_install.shutil.which", lambda name: "uv-CLI-PATH"
    )
    monkeypatch.setattr("corpus_kb.install_layout.is_clone_layout", lambda: True)
    monkeypatch.setattr("corpus_kb.install_layout.extra_install_cwd", lambda: str(tmp_path))
    captured = _run_deps_capture(monkeypatch)
    assert install_python_deps() == 0
    assert captured["args"] == [
        "uv-CLI-PATH",
        "pip",
        "install",
        "--python",
        sys.executable,
        ".",
    ]
    out = capsys.readouterr().out
    assert "uv pip install" in out


def test_install_python_deps_no_pip_no_uv_names_the_fix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No pip module and no uv CLI: keep pip and name the fix."""
    from corpus_kb._setup.deps_install import install_python_deps

    monkeypatch.setattr(
        "corpus_kb._setup.deps_install._pip_module_available", lambda: False
    )
    monkeypatch.setattr("corpus_kb._setup.deps_install.shutil.which", lambda name: None)
    monkeypatch.setattr("corpus_kb.install_layout.is_clone_layout", lambda: True)
    monkeypatch.setattr("corpus_kb.install_layout.extra_install_cwd", lambda: str(tmp_path))
    captured = _run_deps_capture(monkeypatch)
    assert install_python_deps() == 0
    assert captured["args"] == [sys.executable, "-m", "pip", "install", "."]
    assert "no pip module and no uv CLI" in capsys.readouterr().out


def test_setup_parser_accepts_with_dev(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """--with-dev reaches setup_cmd (argparse surface pins the flag name)."""
    seen: dict[str, bool] = {}

    async def _fake_setup_cmd(
        config: Any,
        dry_run: bool,
        fresh: bool,
        build_local: bool = False,
        skip_image_verify: bool = False,
        backend: str = "postgres",
        dsn: str = "",
        with_dev: bool = False,
        assume_yes: bool = False,
    ) -> int:
        seen["with_dev"] = with_dev
        return 0

    monkeypatch.setattr(install_module, "setup_cmd", _fake_setup_cmd)
    monkeypatch.setattr(install_module, "load_config", lambda: {})
    assert install_module.main(["setup", "--dry-run", "--with-dev"]) == 0
    assert seen["with_dev"] is True


# --- Diff-coverage close-outs (fix round 2): the legacy installer's
# apply path, the database-create branch, the moved-weights re-export,
# and the config write-back seam. Every external step is patched.


@pytest.mark.asyncio
async def test_install_cmd_apply_path_runs_the_steps(tmp_path, monkeypatch, capsys) -> None:
    """With --apply the installer runs its steps; no DSN skips the database."""
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    config = _minimal_config(tmp_path)
    with (
        patch.object(install_module, "install_python_deps", return_value=0),
        patch.object(install_module, "install_ollama_model", return_value=0),
        patch.object(install_module, "write_config", return_value=0),
        patch.object(install_module, "print_next_steps"),
    ):
        result = await install_module.install_cmd(config, apply=True, force=True)
    assert result == 0
    out = capsys.readouterr().out
    assert "--apply will modify this machine" in out
    assert "No database connection string" in out


@pytest.mark.asyncio
async def test_install_database_creates_a_missing_database(monkeypatch, capsys) -> None:
    """A missing database is created through the postgres maintenance DSN."""
    import asyncpg

    from corpus_kb._setup import migrate as migrate_module
    from corpus_kb._setup import setup_steps

    monkeypatch.setattr(setup_steps, "_confirm_fn", lambda: lambda _prompt: True)
    executed: list[str] = []

    class _FakeConn:
        async def fetchval(self, _sql, _name):
            return None

        async def execute(self, sql):
            executed.append(sql)

        async def close(self):
            return None

    async def fake_connect(_dsn, timeout=None):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", fake_connect)
    # asyncpg 0.31 removed the private parser; seam it back so the
    # create-branch mechanics stay tested (the debt is db_provision's).
    monkeypatch.setattr(
        asyncpg.connection,
        "_parse_connstring",
        lambda conn_str: {"database": conn_str.rsplit("/", 1)[-1]},
        raising=False,
    )
    monkeypatch.setattr(setup_steps, "install_extension_packages", lambda _apply: 0)

    async def fake_migrations(_conn_str):
        return None

    monkeypatch.setattr(migrate_module, "run_migrations", fake_migrations)
    result = await setup_steps.install_database("postgresql://u:p@localhost:5433/corpus_kb", True)
    assert result == 0
    assert any(sql.startswith("CREATE DATABASE") for sql in executed)
    assert "Created database corpus_kb" in capsys.readouterr().out


def test_setup_steps_weights_wrapper_delegates(monkeypatch, capsys) -> None:
    """The moved provision stays reachable under its historical name."""
    from corpus_kb._setup import setup_steps

    assert setup_steps.install_extraction_weights(apply=False) == 0
    assert "[Step 3b/5]" in capsys.readouterr().out


def test_write_config_writes_local_target_and_invalidates(tmp_path, monkeypatch, capsys) -> None:
    """F2(d): the install command's config step writes ./config.yaml, not home."""
    from corpus_kb._setup import setup_steps

    cfg_path = tmp_path / "config.yaml"
    dsn = "postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb"
    monkeypatch.setenv("CORPUS_KB_CONFIG", str(cfg_path))
    monkeypatch.setattr(setup_steps, "DEFAULT_CONFIG_PATH", tmp_path / "absent-home.yaml")
    assert setup_steps.write_config("novice", {"embedding": {"model": "m"}}, True, dsn=dsn) == 0
    assert cfg_path.exists()
    text = cfg_path.read_text(encoding="utf-8")
    assert "backend: postgres" in text
    out = capsys.readouterr().out
    assert "Created" in out or "Wrote" in out


def test_home_config_present_prints_one_line_and_is_never_written(
    tmp_path, monkeypatch, capsys
) -> None:
    """F2(d) pin: a present home config earns ONE line and zero writes to it."""
    from corpus_kb._setup import setup_steps

    home_cfg = tmp_path / "home.yaml"
    home_cfg.write_text("embedding:\n  model: legacy\n", encoding="utf-8")
    target = tmp_path / "local.yaml"
    monkeypatch.setattr(setup_steps, "DEFAULT_CONFIG_PATH", home_cfg)
    monkeypatch.setenv("CORPUS_KB_CONFIG", str(target))

    dsn = "postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb"
    assert setup_steps.setup_update_config({"database": {}}, "cpu", apply=True, dsn=dsn) == 0

    out = capsys.readouterr().out
    notice = [line for line in out.splitlines() if "does not read it" in line]
    assert len(notice) == 1
    assert "merge them into" in notice[0]
    # The home file keeps its exact bytes; the local target carries the pair.
    assert home_cfg.read_text(encoding="utf-8") == "embedding:\n  model: legacy\n"
    assert "backend: postgres" in target.read_text(encoding="utf-8")
