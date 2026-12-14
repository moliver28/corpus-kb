"""bootstrap: a bare machine gets uv and Ollama; nothing runs for real."""

from __future__ import annotations

import subprocess
from pathlib import Path

import bootstrap
import pytest


def _ok(*_a, **_k):
    return subprocess.CompletedProcess([], 0, "", "")


def test_ensure_uv_returns_existing(monkeypatch):
    monkeypatch.setattr(bootstrap, "find_uv", lambda: "/x/uv")
    monkeypatch.setattr(bootstrap, "_run", lambda *a, **k: pytest.fail("must not install"))
    assert bootstrap.ensure_uv() == "/x/uv"


def test_ensure_uv_installs_when_missing(monkeypatch, tmp_path):
    found = iter([None, "/home/u/.local/bin/uv"])
    monkeypatch.setattr(bootstrap, "find_uv", lambda: next(found))
    monkeypatch.setattr(bootstrap, "_is_windows", lambda: False)
    monkeypatch.setattr(bootstrap, "_download", lambda url, dest: dest)
    seen = []
    monkeypatch.setattr(bootstrap, "_run", lambda cmd, **k: seen.append((cmd, k)) or _ok())
    assert bootstrap.ensure_uv().endswith("uv")
    assert seen[0][0][0] == "sh"
    assert seen[0][1]["env"]["UV_NO_MODIFY_PATH"] == "1"


def test_ensure_uv_failure_names_the_fix(monkeypatch):
    monkeypatch.setattr(bootstrap, "find_uv", lambda: None)
    monkeypatch.setattr(bootstrap, "_is_windows", lambda: False)
    monkeypatch.setattr(bootstrap, "_download", lambda url, dest: dest)
    monkeypatch.setattr(bootstrap, "_run", lambda *a, **k: subprocess.CompletedProcess([], 1, "", "boom"))
    with pytest.raises(bootstrap.BootstrapError, match="docs.astral.sh"):
        bootstrap.ensure_uv()


def test_ensure_ollama_pulls_missing_model(monkeypatch):
    monkeypatch.setattr(bootstrap, "find_ollama", lambda: "/o/ollama")
    monkeypatch.setattr(bootstrap, "start_ollama", lambda b: None)
    monkeypatch.setattr(bootstrap, "ollama_models", lambda: ["qwen3:8b"])
    seen = []
    monkeypatch.setattr(bootstrap, "_run", lambda cmd, **k: seen.append(cmd) or _ok())
    bootstrap.ensure_ollama()
    assert seen == [["/o/ollama", "pull", bootstrap.EMBEDDING_MODEL]]


def test_ensure_ollama_skips_pull_when_present(monkeypatch):
    monkeypatch.setattr(bootstrap, "find_ollama", lambda: "/o/ollama")
    monkeypatch.setattr(bootstrap, "start_ollama", lambda b: None)
    monkeypatch.setattr(bootstrap, "ollama_models", lambda: [bootstrap.EMBEDDING_MODEL])
    monkeypatch.setattr(bootstrap, "_run", lambda *a, **k: pytest.fail("must not pull"))
    bootstrap.ensure_ollama()


def test_install_ollama_fails_with_url_when_binary_absent(monkeypatch):
    monkeypatch.setattr(bootstrap.platform, "system", lambda: "Linux")
    monkeypatch.setattr(bootstrap.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(bootstrap, "_extract_archive", lambda a, d: None)
    monkeypatch.setattr(bootstrap, "_download", lambda url, dest: dest)
    monkeypatch.setattr(bootstrap, "_run", lambda *a, **k: _ok())
    monkeypatch.setattr(bootstrap, "find_ollama", lambda: None)
    with pytest.raises(bootstrap.BootstrapError, match="ollama.com"):
        bootstrap.install_ollama()


def test_sync_command_pins_python_and_extras():
    import engine_install

    cmd = engine_install._sync_command()
    assert cmd[cmd.index("--python") + 1] == bootstrap.PYTHON_VERSION
    assert "duckdb" in cmd


def test_default_sync_is_duckdb_only_and_extras_are_lazy(monkeypatch, tmp_path):
    import engine_install

    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path))
    cmd = engine_install._sync_command()
    assert [cmd[i + 1] for i, c in enumerate(cmd) if c == "--extra"] == ["duckdb"]
    (tmp_path / engine_install.EXTRAS_FILE).write_text('["topics"]', encoding="utf-8")
    cmd = engine_install._sync_command()
    assert [cmd[i + 1] for i, c in enumerate(cmd) if c == "--extra"] == ["duckdb", "topics"]


def test_ensure_extra_rejects_unknown_names():
    import engine_install

    with pytest.raises(engine_install.EngineInstallError, match="Unknown extra"):
        engine_install.ensure_extra("torch")


def test_linux_without_zstd_uses_uv_zstandard(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(bootstrap.shutil, "which", lambda n: None)
    monkeypatch.setattr(bootstrap, "ensure_uv", lambda: "/u/uv")
    monkeypatch.setattr(bootstrap, "_run", lambda cmd, **k: seen.append(cmd) or _ok())
    bootstrap._extract_archive(tmp_path / "ollama.tar.zst", tmp_path / "out")
    assert seen[0][:5] == ["/u/uv", "run", "--no-project", "--with", "zstandard"]
