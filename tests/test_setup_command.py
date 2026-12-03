"""Tests for the `corpus-kb setup` installer subcommand."""

from __future__ import annotations

import importlib.util
import sys
from io import StringIO
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest


def _load_install_module() -> ModuleType:
    """Load the installer module without adding it to sys.path."""
    install_path = Path(__file__).parent.parent / "src" / "corpus_kb" / "_setup" / "install.py"
    spec = importlib.util.spec_from_file_location("install", install_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["install"] = module
    spec.loader.exec_module(module)
    return module


install = _load_install_module()


class _Mem:
    """Tiny psutil virtual_memory stub."""

    def __init__(self, total: int) -> None:
        self.total = total


@pytest.mark.asyncio
async def test_setup_dry_run_lists_all_steps() -> None:
    """`setup --dry-run` prints every step and exits 0 without side effects."""
    stdout_capture = StringIO()
    config = {
        "installer": {
            "profiles": {
                "balanced": {
                    "ram_gb_max": 16,
                    "vram_gb_max": 4,
                    "model": "nomic-embed-text",
                    "llm": "qwen3:4b",
                }
            }
        },
        "database": {"connection_string": "postgresql://u:p@localhost:5433/db"},
    }
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install.psutil, "virtual_memory", return_value=_Mem(8 * 1024**3)),
        patch.object(install.psutil, "cpu_count", return_value=4),
        patch.object(install, "_detect_gpu_vram_gb", return_value=(0.0, False)),
        patch.object(install, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install.setup_cmd(config, dry_run=True, fresh=False, backend="postgres")

    assert result == 0
    output = stdout_capture.getvalue()
    assert "=== Corpus-KB One-Line Setup ===" in output
    assert "docker compose -f compose.yaml up -d" in output
    assert "run: pip install ." in output
    assert "pip install -e" not in output
    assert "migrations" in output.lower()
    assert "AGE + pgml" in output
    assert "ollama pull qwen3-embedding:4b" in output
    assert "qwen3:4b" in output
    assert "write" in output.lower() and "config.yaml" in output
    assert "This was a dry run" in output


@pytest.mark.asyncio
async def test_setup_dry_run_with_dev_shows_editable_dev_install() -> None:
    """`setup --dry-run --with-dev` prints the editable dev install in a clone."""
    stdout_capture = StringIO()
    config = {
        "installer": {},
        "database": {"connection_string": "postgresql://u:p@localhost:5433/db"},
    }
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install.psutil, "virtual_memory", return_value=_Mem(8 * 1024**3)),
        patch.object(install.psutil, "cpu_count", return_value=4),
        patch.object(install, "_detect_gpu_vram_gb", return_value=(0.0, False)),
        patch.object(install, "_find_compose_command", return_value="docker compose"),
        patch("corpus_kb.install_layout.is_clone_layout", return_value=True),
    ):
        result = await install.setup_cmd(config, dry_run=True, fresh=False, with_dev=True)

    assert result == 0
    assert 'run: pip install -e ".[dev]"' in stdout_capture.getvalue()


@pytest.mark.asyncio
async def test_setup_dry_run_installed_layout_uses_package_name() -> None:
    """Installed layouts print package-name pip commands for both plain and --with-dev."""
    config = {
        "installer": {},
        "database": {"connection_string": "postgresql://u:p@localhost:5433/db"},
    }
    for with_dev, expected in (
        (False, "run: pip install corpus-kb"),
        (True, 'run: pip install "corpus-kb[dev]"'),
    ):
        stdout_capture = StringIO()
        with (
            patch.object(sys, "stdout", stdout_capture),
            patch.object(install.psutil, "virtual_memory", return_value=_Mem(8 * 1024**3)),
            patch.object(install.psutil, "cpu_count", return_value=4),
            patch.object(install, "_detect_gpu_vram_gb", return_value=(0.0, False)),
            patch.object(install, "_find_compose_command", return_value="docker compose"),
            patch("corpus_kb.install_layout.is_clone_layout", return_value=False),
        ):
            result = await install.setup_cmd(config, dry_run=True, fresh=False, with_dev=with_dev)
        assert result == 0
        output = stdout_capture.getvalue()
        assert expected in output
        assert "pip install -e" not in output


@pytest.mark.asyncio
async def test_setup_dry_run_build_local_lists_local_dockerfile() -> None:
    """`setup --dry-run --build-local` shows the local Dockerfile build path."""
    stdout_capture = StringIO()
    config = {
        "installer": {
            "profiles": {
                "balanced": {
                    "ram_gb_max": 16,
                    "vram_gb_max": 4,
                    "model": "nomic-embed-text",
                    "llm": "qwen3:4b",
                }
            }
        },
        "database": {"connection_string": "postgresql://u:p@localhost:5433/db"},
    }
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install.psutil, "virtual_memory", return_value=_Mem(8 * 1024**3)),
        patch.object(install.psutil, "cpu_count", return_value=4),
        patch.object(install, "_detect_gpu_vram_gb", return_value=(0.0, False)),
        patch.object(install, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install.setup_cmd(
            config, dry_run=True, fresh=False, build_local=True, backend="postgres"
        )

    assert result == 0
    output = stdout_capture.getvalue()
    assert "docker compose -f compose.yaml -f compose.build-local.yaml up -d --build" in output
    assert "docker/postgres/Dockerfile" in output


@pytest.mark.asyncio
async def test_setup_dry_run_uses_default_dsn_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """When no connection string is provided, setup falls back to the default DSN."""
    # Establish the stated precondition: the env override must be ABSENT.
    # The postgres-service CI leg exports CORPUS_KB_DATABASE_URL, and the
    # installer reads it at call time.
    monkeypatch.delenv("CORPUS_KB_DATABASE_URL", raising=False)
    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install.psutil, "virtual_memory", return_value=_Mem(8 * 1024**3)),
        patch.object(install.psutil, "cpu_count", return_value=4),
        patch.object(install, "_detect_gpu_vram_gb", return_value=(0.0, False)),
    ):
        result = await install.setup_cmd(
            {
                "installer": {},
                "database": {"backend": "postgres"},
            },
            dry_run=True,
            fresh=False,
            backend="postgres",
        )

    assert result == 0
    output = stdout_capture.getvalue()
    assert "postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb" in output


@pytest.mark.asyncio
async def test_setup_dry_run_reports_missing_docker() -> None:
    """If docker is not installed, dry-run states the fact but still exits 0."""
    stdout_capture = StringIO()
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install, "_find_compose_command", return_value=None),
        patch.object(install.psutil, "virtual_memory", return_value=_Mem(8 * 1024**3)),
        patch.object(install.psutil, "cpu_count", return_value=4),
        patch.object(install, "_detect_gpu_vram_gb", return_value=(0.0, False)),
    ):
        result = await install.setup_cmd(
            {
                "installer": {},
                "database": {"backend": "postgres"},
            },
            dry_run=True,
            fresh=False,
            backend="postgres",
        )

    assert result == 0
    output = stdout_capture.getvalue()
    assert "not found; install Docker to proceed" in output
    assert "corpus-kb setup --backend duckdb" in output


@pytest.mark.asyncio
async def test_setup_dry_run_lists_pull_step_and_concurrency() -> None:
    """The dry run lists the image pull step and its overlap with the model pulls."""
    stdout_capture = StringIO()
    config = {
        "installer": {},
        "database": {"connection_string": "postgresql://u:p@localhost:5433/db"},
    }
    with (
        patch.object(sys, "stdout", stdout_capture),
        patch.object(install.psutil, "virtual_memory", return_value=_Mem(8 * 1024**3)),
        patch.object(install.psutil, "cpu_count", return_value=4),
        patch.object(install, "_detect_gpu_vram_gb", return_value=(0.0, False)),
        patch.object(install, "_find_compose_command", return_value="docker compose"),
    ):
        result = await install.setup_cmd(config, dry_run=True, fresh=False, backend="postgres")

    assert result == 0
    output = stdout_capture.getvalue()
    assert "Pull the Docker stack images" in output
    assert "docker compose -f compose.yaml pull" in output
    assert "concurrent" in output.lower()
    assert "Pre-pull extraction model weights" in output
    assert "docker compose -f compose.yaml up -d" in output


def test_setup_dry_run_reports_completed_phases() -> None:
    """A checkpointed dry run names every phase it will skip."""
    from corpus_kb._setup.setup_plan import setup_print_dry_run_steps

    stdout_capture = StringIO()
    with patch.object(sys, "stdout", stdout_capture):
        setup_print_dry_run_steps(
            "docker compose",
            "postgresql://u:p@localhost:5433/db",
            "mid",
            state={"completed": ["pull", "models"]},
        )
    out = stdout_capture.getvalue()
    assert out.count("already completed; will be skipped") == 2


def test_setup_dry_run_defaults_the_checkpoint_state() -> None:
    """Omitting the state starts the plan from an empty checkpoint."""
    from corpus_kb._setup.setup_plan import setup_print_dry_run_steps

    stdout_capture = StringIO()
    with patch.object(sys, "stdout", stdout_capture):
        setup_print_dry_run_steps("docker compose", "postgresql://u:p@localhost:5433/db", "mid")
    out = stdout_capture.getvalue()
    assert "concurrent" in out.lower()
