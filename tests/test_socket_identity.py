"""The socket identity facts (F3a): token file, store fingerprint, store name.

Design: end-user-laziness-design.md section 6 F3 + section 10. The token
file lives in the data home with mode 0600. The fingerprint is a SHA256
over the CANONICAL store id, never the DSN text (a DSN can carry a
password). Both the server and the client derive the same facts from the
same config, so two processes agree without a shared parent.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from corpus_kb.socket_identity import (
    IDENTITY_METHOD,
    SOCKET_LINE_LIMIT,
    ServerIdentity,
    store_fingerprint,
    store_name_of,
    token_path,
    write_token,
)

DSN_A = "duckdb:///C:/data/alpha.duckdb"
DSN_B = "duckdb:///C:/data/beta.duckdb"


def test_line_limit_is_explicit_64kib() -> None:
    """The reader cap is a named constant, not the implicit library default."""
    assert SOCKET_LINE_LIMIT == 64 * 1024


def test_fingerprint_is_stable_and_store_specific() -> None:
    """The same DSN fingerprints identically; a different store differs."""
    assert store_fingerprint(DSN_A) == store_fingerprint(DSN_A)
    assert store_fingerprint(DSN_A) != store_fingerprint(DSN_B)


def test_fingerprint_never_carries_the_dsn_text() -> None:
    """The fingerprint is a bare SHA256 hex digest; the DSN text is absent.

    A Postgres DSN can hold a password, so the answer carries only the
    one-way digest, never the string it was built from.
    """
    secret_dsn = "postgresql://owner:s3cret-pw@127.0.0.1:5432/kb"
    fp = store_fingerprint(secret_dsn)
    assert fp == store_fingerprint(secret_dsn)
    assert "s3cret-pw" not in fp
    assert len(fp) == 64
    int(fp, 16)  # a hex digest, nothing else


def test_fingerprint_canonicalizes_duckdb_spellings(tmp_path: Path) -> None:
    """Two spellings of the same DuckDB file fingerprint identically.

    The canonical id is the resolved absolute path (lowercased), so
    ``duckdb:///X`` and ``duckdb:///./X`` in one working directory agree.
    """
    file = tmp_path / "corpus.duckdb"
    bare = f"duckdb:///{file}"
    dotted = f"duckdb:///{tmp_path / '.' / 'corpus.duckdb'}"
    assert store_fingerprint(bare) == store_fingerprint(dotted)


def test_store_name_names_the_store_not_the_credentials() -> None:
    """The identity answer names the store; it never carries the DSN."""
    assert store_name_of(DSN_A) == "alpha.duckdb"
    pg_name = store_name_of("postgresql://owner:pw@127.0.0.1:5432/kb")
    assert pg_name == "kb"
    assert "pw" not in pg_name


def test_token_path_is_per_server_in_the_data_home() -> None:
    """One token file per server port, under the data home."""
    cfg = {"server": {"port": 8123}}
    path = token_path(cfg)
    assert path.parent.name == ".corpus-kb"
    assert path.name == "server-8123.token"


def test_write_token_creates_a_random_mode_0600_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """write_token stores a fresh random token; a second call replaces it.

    The POSIX mode check is skipped on Windows: NTFS ACLs do not carry
    POSIX modes, and the file lands under the user profile either way.
    """
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    cfg = {"server": {"port": 8123}}

    first = write_token(cfg)
    path = token_path(cfg)
    assert path.exists()
    assert first == path.read_text(encoding="utf-8").strip()
    assert len(first) >= 32
    if sys.platform != "win32":
        mode = path.stat().st_mode & 0o777
        assert mode == 0o600

    second = write_token(cfg)
    assert second != first
    assert path.read_text(encoding="utf-8").strip() == second


def test_posix_case_variants_do_not_share_a_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    """normcase is identity on POSIX: two case-variant paths stay two stores.

    Momus P2: the old unconditional ``.lower()`` collided them, which
    made ``resolve_route`` fail OPEN (route into the wrong file). The
    Windows arm is skipped — there normcase lowercases, and NTFS is
    case-insensitive, so the match is correct.
    """
    if sys.platform == "win32":
        pytest.skip("normcase lowercases on Windows; the match is correct there")
    monkeypatch.setattr(os.path, "normcase", lambda p: p)
    assert store_fingerprint("duckdb:///data/KB.duckdb") != store_fingerprint(
        "duckdb:///data/kb.duckdb"
    )


def test_write_token_tightens_a_pre_existing_loose_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fchmod tightens the mode even when the token file already existed."""
    if sys.platform == "win32":
        pytest.skip("POSIX mode semantics; chmod is a no-op on Windows")
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    cfg = {"server": {"port": 8124}}
    path = token_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("stale", encoding="utf-8")
    path.chmod(0o644)

    write_token(cfg)

    assert path.stat().st_mode & 0o777 == 0o600


def test_write_token_locks_windows_acl_to_the_current_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows: the temp file clears other ACEs and grants only the user."""
    import corpus_kb.socket_identity as socket_identity_module

    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(args: list[str], **kwargs: object) -> object:
        calls.append((list(args), kwargs))
        return None

    monkeypatch.setattr(socket_identity_module, "_WINDOWS", True)
    monkeypatch.setattr(socket_identity_module.subprocess, "run", fake_run)
    monkeypatch.setenv("USERNAME", "corpus-user")
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    cfg = {"server": {"port": 8125}}

    write_token(cfg)

    path = token_path(cfg)
    temp = path.with_name(f".{path.name}.tmp")
    kwargs = {"check": True, "capture_output": True}
    assert calls == [
        (["icacls", str(temp), "/reset"], kwargs),
        (
            ["icacls", str(temp), "/inheritance:r", "/grant:r", "corpus-user:F"],
            kwargs,
        ),
    ]
    assert not temp.exists()
    assert path.exists()


def test_write_token_windows_acl_failure_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows: icacls failure leaves no token file on disk."""
    import corpus_kb.socket_identity as socket_identity_module

    def fail_run(args: list[str], **kwargs: object) -> object:
        raise OSError("icacls failed")

    monkeypatch.setattr(socket_identity_module, "_WINDOWS", True)
    monkeypatch.setattr(socket_identity_module.subprocess, "run", fail_run)
    monkeypatch.setenv("USERNAME", "corpus-user")
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    cfg = {"server": {"port": 8126}}

    with pytest.raises(OSError, match="icacls failed"):
        write_token(cfg)

    path = token_path(cfg)
    temp = path.with_name(f".{path.name}.tmp")
    assert not path.exists()
    assert not temp.exists()


def test_write_token_windows_requires_username(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows: a missing USERNAME refuses before any token lands."""
    import corpus_kb.socket_identity as socket_identity_module

    monkeypatch.setattr(socket_identity_module, "_WINDOWS", True)
    monkeypatch.delenv("USERNAME", raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    cfg = {"server": {"port": 8127}}

    with pytest.raises(OSError, match="USERNAME"):
        write_token(cfg)

    assert not token_path(cfg).exists()


def test_identity_method_is_reserved_name() -> None:
    """The identity request rides the reserved ``server_info`` method."""
    assert IDENTITY_METHOD == "server_info"
    assert isinstance(ServerIdentity.__annotations__, dict)
