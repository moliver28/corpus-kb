"""Token write safety regressions (RED-A-13).

``write_token`` refuses a symlink at the token path without touching its
target, writes atomically with mode 0600 from an exclusive temp file, and
creates the data home with mode 0700.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from corpus_kb import socket_identity
from corpus_kb.socket_identity import token_path, write_token


def test_write_token_refuses_symlink_without_touching_victim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(socket_identity, "_DATA_HOME", home)
    cfg = {"server": {"port": 18012}}
    home.mkdir(parents=True, exist_ok=True)
    victim = home / "victim.txt"
    victim.write_text("do not overwrite", encoding="utf-8")
    victim.chmod(0o644)
    target = token_path(cfg)
    target.symlink_to(victim)

    with pytest.raises(OSError, match="symlink"):
        write_token(cfg)

    assert victim.read_text(encoding="utf-8") == "do not overwrite"
    if sys.platform != "win32":
        assert victim.stat().st_mode & 0o777 == 0o644
    assert target.is_symlink()


def test_write_token_creates_data_home_0700_and_token_0600(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(socket_identity, "_DATA_HOME", home)
    cfg = {"server": {"port": 18015}}
    token = write_token(cfg)
    path = token_path(cfg)
    assert path.read_text(encoding="utf-8").strip() == token
    assert [entry.name for entry in home.iterdir()] == [path.name]
    if sys.platform != "win32":
        assert home.stat().st_mode & 0o777 == 0o700
        assert path.stat().st_mode & 0o777 == 0o600
