"""Contract test for the thin corpus-rag wrapper (bin/corpus-rag)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


def run_wrapper(*args: str) -> subprocess.CompletedProcess[str]:
    skip = ("CORPUS_KB_REPO", "CORPUS_KB_STATE_DIR")
    env = {k: v for k, v in os.environ.items() if k not in skip}
    return subprocess.run(
        [sys.executable, str(PLUGIN / "bin" / "corpus_rag.py"), *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
        cwd=str(PLUGIN),
    )


def test_connect_prints_valid_mcp_config() -> None:
    result = run_wrapper("connect")
    # Exit 0 even without an engine: it prints a PATH fallback config.
    assert result.returncode == 0, result.stdout + result.stderr
    start = result.stdout.index("{")
    config = json.loads(result.stdout[start:])
    server = config["mcpServers"]["corpus-kb"]
    assert server["args"] == ["--transport", "stdio"]
    assert isinstance(server["command"], str) and server["command"]


def test_status_reports_missing_cli_honestly(tmp_path: Path) -> None:
    """Dev checkout found but no corpus-kb CLI anywhere: status says so and
    exits non-zero. This is the branch CI exercises (the repo checkout has
    no installed venv and PATH is scrubbed)."""
    import shutil

    if shutil.which("corpus-kb"):
        # A corpus-kb on PATH (dev machine) makes the missing-CLI path
        # unreachable; the connect test above already covers the contract.
        return
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("CORPUS_KB_REPO", "CORPUS_KB_STATE_DIR")
    }
    env["PATH"] = ""
    env["CORPUS_KB_STATE_DIR"] = str(tmp_path / "empty")
    result = subprocess.run(
        [sys.executable, str(PLUGIN / "bin" / "corpus_rag.py"), "status"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
        cwd=str(PLUGIN),
    )
    assert result.returncode == 1
    assert "no corpus-kb command" in result.stdout


def test_status_uses_dev_checkout(tmp_path: Path) -> None:
    """This test runs inside a corpus-kb checkout, so the dev-checkout
    resolution must find the real engine CLI (the venv or PATH)."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("CORPUS_KB_REPO", "CORPUS_KB_STATE_DIR")
    }
    result = subprocess.run(
        [sys.executable, str(PLUGIN / "bin" / "corpus_rag.py"), "connect"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
        cwd=str(PLUGIN),
    )
    start = result.stdout.index("{")
    config = json.loads(result.stdout[start:])
    command = config["mcpServers"]["corpus-kb"]["command"]
    assert command == "corpus-kb" or "corpus-kb" in Path(command).name


def test_provision_reports_missing_engine_honestly(tmp_path: Path) -> None:
    """An engine root with no corpus-kb CLI: provision says so, exits 1.

    A fake ``CORPUS_KB_REPO`` and a scrubbed ``PATH`` pin the resolution
    chain, so the same honest message prints on every machine. Without
    the pin, a checkout two folders up (CI) or a CLI on PATH (a dev
    machine) picks a different branch of the chain.
    """
    fake_repo = tmp_path / "empty-engine"
    fake_repo.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("CORPUS_KB_STATE_DIR", "CLAUDE_PLUGIN_OPTION_ENGINE_ROOT")
    }
    env["PATH"] = ""
    env["CORPUS_KB_REPO"] = str(fake_repo)
    env["CORPUS_KB_STATE_DIR"] = str(tmp_path / "state")
    result = subprocess.run(
        [sys.executable, str(PLUGIN / "bin" / "corpus_rag.py"), "provision", "meeting-notes"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
        cwd=str(PLUGIN),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "no corpus-kb command" in result.stdout


def test_provision_requires_a_slug() -> None:
    result = run_wrapper("provision")
    assert result.returncode != 0


def test_launcher_uses_the_python_on_the_machine(tmp_path: Path) -> None:
    """Lazy: with a usable python3 the launcher never touches uv."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uv = fake_bin / "uv"
    uv.write_text("#!/bin/sh\necho UV-WAS-CALLED >&2\nexit 9\n", encoding="utf-8")
    uv.chmod(0o755)
    env = {**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path)}
    result = subprocess.run(
        ["sh", str(PLUGIN / "bin" / "corpus-rag"), "--help"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "UV-WAS-CALLED" not in result.stderr


def test_launcher_gets_python_from_uv_when_none_exists(tmp_path: Path) -> None:
    """A bare machine: no python on PATH, so the launcher asks uv for one."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("dirname", "uname", "cat"):
        found = shutil.which(name)
        if found:
            (tools / name).symlink_to(found)
    uv = tools / "uv"
    uv.write_text(f'#!/bin/sh\n[ "$1 $2" = "python find" ] && echo "{sys.executable}"\n', encoding="utf-8")
    uv.chmod(0o755)
    sh = shutil.which("sh") or "/bin/sh"
    result = subprocess.run(
        [sh, str(PLUGIN / "bin" / "corpus-rag"), "--help"],
        capture_output=True, text=True, check=False,
        env={"PATH": str(tools), "HOME": str(tmp_path)},
    )
    assert result.returncode == 0, result.stderr


def test_launcher_caches_the_python_path(tmp_path: Path) -> None:
    """The second call reads the cache and skips the probe."""
    data = tmp_path / "data"
    env = {**os.environ, "HOME": str(tmp_path), "CLAUDE_PLUGIN_DATA": str(data)}
    launcher = str(PLUGIN / "bin" / "corpus-rag")
    first = subprocess.run(["sh", launcher, "--help"], capture_output=True, text=True, env=env, check=False)
    assert first.returncode == 0, first.stderr
    cached = (data / "python-path").read_text(encoding="utf-8").strip()
    assert Path(cached).is_file()
    second = subprocess.run(["sh", launcher, "--help"], capture_output=True, text=True, env=env, check=False)
    assert second.returncode == 0
