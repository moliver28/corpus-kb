"""Security stress: ReDoS, YAML bombs, and deep JSON bodies.

Regex checks run in a subprocess with a wall-clock timeout, so a
regression fails fast instead of hanging the suite. YAML loaders must
answer typed ConfigError/ValidationError for alias bombs, deep nesting,
and oversized documents. Deep JSON at /api must be a clean 400/413.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from corpus_kb.api.http import create_http_app
from corpus_kb.config import load_config
from corpus_kb.errors import ConfigError, ValidationError
from corpus_kb.profiles.loader import load_profile


def _run_guarded(code: str, timeout: float = 8.0) -> str:
    """Run Python code in a child process; fail when it hangs or errors."""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"guarded run exceeded {timeout}s (possible ReDoS or bomb)")
    if proc.returncode != 0:
        pytest.fail(f"guarded run failed: {proc.stderr[-600:]}")
    return proc.stdout.strip()


def _alias_bomb() -> str:
    """Billion-laughs style YAML with 10x expansion per level."""
    lines = ["a: &a [1,1,1,1,1,1,1,1,1,1]"]
    previous = "a"
    for offset in range(10):
        current = chr(ord("b") + offset)
        lines.append(f"{current}: &{current} [" + ",".join([f"*{previous}"] * 10) + "]")
        previous = current
    return "\n".join(lines) + "\n"


def _profile_alias_bomb() -> str:
    """Alias bomb nested only under the known description key."""
    lines = ["name: bomb", "description:", "  - &a [1,1,1,1,1,1,1,1,1,1]"]
    previous = "a"
    for offset in range(8):
        current = chr(ord("b") + offset)
        lines.append(f"  - &{current} [" + ",".join([f"*{previous}"] * 10) + "]")
        previous = current
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize(
    ("module", "symbol"),
    [
        ("corpus_kb.research.role_headers", "EMAIL_RE"),
        ("corpus_kb.tools.pipeline.transcript_meta", "EMAIL_RE"),
    ],
)
def test_email_regex_does_not_backtrack_catastrophically(module: str, symbol: str) -> None:
    code = (
        "from importlib import import_module\n"
        f"rx = import_module({module!r}).{symbol}\n"
        "assert rx.search('a@' + 'a' * 200000 + '!') is None\n"
        "rx.search('a@' + 'a.' * 100000 + '!')\n"
        "print('ok')\n"
    )
    assert _run_guarded(code, timeout=5.0) == "ok"


def test_header_identity_parsers_bound_long_lines() -> None:
    code = (
        "from corpus_kb.research.role_headers import "
        "header_identity_pairs, speaker_identity_pairs\n"
        "raw = 'a@' + 'a' * 500000 + '!\\n'\n"
        "assert header_identity_pairs(raw) == []\n"
        "assert speaker_identity_pairs(raw.strip()) == []\n"
        "print('ok')\n"
    )
    assert _run_guarded(code, timeout=5.0) == "ok"


def test_config_alias_bomb_is_a_typed_error_without_hanging(tmp_path: Path) -> None:
    path = tmp_path / "bomb.yaml"
    path.write_text(_alias_bomb(), encoding="utf-8")
    code = (
        "from corpus_kb.config import invalidate_config_cache, load_config\n"
        "from corpus_kb.errors import ConfigError\n"
        "invalidate_config_cache()\n"
        "try:\n"
        f"    load_config({str(path)!r})\n"
        "except ConfigError:\n"
        "    print('typed')\n"
        "else:\n"
        "    raise SystemExit('accepted an alias bomb')\n"
    )
    assert _run_guarded(code, timeout=5.0) == "typed"


def test_profile_alias_bomb_is_a_typed_error(tmp_path: Path) -> None:
    (tmp_path / "bomb.yaml").write_text(_profile_alias_bomb(), encoding="utf-8")
    config = {"profiles": {"dir": str(tmp_path)}, "ingestion": {"profile": "bomb"}}
    with pytest.raises(ValidationError, match="aliases"):
        load_profile(config)


def test_deep_nested_yaml_is_typed_for_config_and_profile(tmp_path: Path) -> None:
    deep = "a: " + "[" * 1500 + "]" * 1500
    config_path = tmp_path / "deep.yaml"
    config_path.write_text(deep, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(str(config_path))
    profile_path = tmp_path / "deep-profile.yaml"
    profile_path.write_text("name: deep-profile\nx: " + "[" * 1500 + "]" * 1500, encoding="utf-8")
    config = {
        "profiles": {"dir": str(tmp_path)},
        "ingestion": {"profile": "deep-profile"},
    }
    with pytest.raises(ValidationError):
        load_profile(config)


def test_oversize_single_doc_yaml_is_typed_for_config_and_profile(tmp_path: Path) -> None:
    big = "a" * (10 * 1024 * 1024)
    config_path = tmp_path / "big.yaml"
    config_path.write_text("description: " + big, encoding="utf-8")
    with pytest.raises(ConfigError, match="larger than"):
        load_config(str(config_path))
    profile_path = tmp_path / "big-profile.yaml"
    profile_path.write_text("name: big-profile\ndescription: " + big, encoding="utf-8")
    config = {
        "profiles": {"dir": str(tmp_path)},
        "ingestion": {"profile": "big-profile"},
    }
    with pytest.raises(ValidationError, match="larger than"):
        load_profile(config)


@pytest.mark.parametrize("path", ["/api/ingest/text", "/api/query/sql"])
def test_deep_json_body_is_a_clean_400_not_recursion(path: str) -> None:
    client = TestClient(create_http_app(), raise_server_exceptions=False)
    body = b"[" * 5000 + b"0" + b"]" * 5000
    response = client.post(path, content=body, headers={"content-type": "application/json"})
    assert response.status_code in (400, 413)
    assert "RecursionError" not in response.text
    payload = response.json()
    assert payload["status"] == "error"
    assert payload["error_type"] != "internal_error"
