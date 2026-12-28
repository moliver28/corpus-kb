"""Security stress: filename and artifact path containment.

Covers the filename-bearing surfaces that write or resolve files:
upload names, profile/seed names, FTS schema/table names, and the
corpus-rag plugin's artifact writers. Traversal and NUL bytes are
refused; Unicode homoglyphs are rejected consistently where the
surface is ASCII-only and kept as one safe leaf elsewhere.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from corpus_kb.errors import ValidationError
from corpus_kb.profiles.loader import safe_profile_path
from corpus_kb.storage.duckdb_fts import fts_schema
from corpus_kb.tools.ingest_upload_tools import sanitize_filename


def _load_uxr_files() -> ModuleType:
    """Load the stdlib-only plugin writer module from its file."""
    path = Path(__file__).resolve().parents[1] / "plugins" / "corpus-rag" / "uxr_files.py"
    spec = importlib.util.spec_from_file_location("security_stress_uxr_files", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd", "passwd"),
        ("..\\..\\windows\\evil.txt", "evil.txt"),
        ("dir/sub/name.md", "name.md"),
        ("résumé.pdf", "résumé.pdf"),
        ("知识库.md", "知识库.md"),
        ("\uff0e\uff0e\uff0fetc", "\uff0e\uff0e\uff0fetc"),
    ],
)
def test_upload_filename_keeps_only_one_safe_leaf(raw: str, expected: str) -> None:
    name = sanitize_filename(raw)
    assert name == expected
    assert Path(name).name == name


@pytest.mark.parametrize(
    "raw",
    ["", "   ", ".", "..", "../..", "a\x00b.txt", "..\\..", "\\"],
)
def test_upload_filename_rejects_junk_and_nul_bytes(raw: str) -> None:
    with pytest.raises(ValidationError):
        sanitize_filename(raw)


@pytest.mark.parametrize(
    "leaf",
    [
        "../escape.yaml",
        "sub/../../escape.yaml",
        "..\\escape.yaml",
        "prof\u0456le.yaml",
        "深い.yaml",
        ".hidden",
        "bad name.yaml",
        "a\x00.yaml",
    ],
)
def test_profile_and_seed_paths_reject_escapes_and_non_ascii(tmp_path: Path, leaf: str) -> None:
    with pytest.raises(ValidationError):
        safe_profile_path(str(tmp_path), leaf)


def test_profile_path_accepts_nested_ascii_inside_the_base(tmp_path: Path) -> None:
    base = tmp_path / "profiles"
    base.mkdir()
    path = Path(safe_profile_path(str(base), "seeds/team.v1.yaml"))
    assert path == (base / "seeds" / "team.v1.yaml").resolve()
    assert path.is_relative_to(base.resolve())


@pytest.mark.parametrize(
    "table",
    ["../../etc/passwd", "chunks; DROP TABLE chunks", "chunks.x", "chunks\u0456"],
)
def test_fts_schema_refuses_unsafe_table_names(table: str) -> None:
    with pytest.raises(ValidationError):
        fts_schema(table)


def test_fts_schema_accepts_a_plain_table_name() -> None:
    assert fts_schema("chunks") == "fts_main_chunks"


def test_plugin_stub_writer_refuses_traversal(tmp_path: Path) -> None:
    uxr = _load_uxr_files()
    root = tmp_path / "root"
    root.mkdir()
    for slug in ["../../../escaped", "sub/escape", "..\\escape", "bad\x00slug", "..", "."]:
        with pytest.raises(ValueError):
            uxr.write_stubs(root, [{"slug": slug, "path": "x"}], "2026-12-27")
    assert not (tmp_path / "escaped.md").exists()
    assert not (root / "sources").exists()
    written = uxr.write_stubs(root, [{"slug": "p1", "path": "x"}], "2026-12-27")
    assert written == [root / "sources" / "corpus" / "p1.md"]


def test_plugin_summary_writer_refuses_traversal(tmp_path: Path) -> None:
    uxr = _load_uxr_files()
    root = tmp_path / "root"
    interviews = root / "interviews"
    interviews.mkdir(parents=True)
    victim = root / "victim-summary.md"
    victim.write_text("keep\n", encoding="utf-8")
    (interviews / "s1-summary.md").write_text("Session\n", encoding="utf-8")
    for session in ["../victim", "..\\victim", "sub/s1", "bad\x00x"]:
        with pytest.raises(ValueError):
            uxr.apply_summaries(root, {session: ["- H1: yes"]})
    assert victim.read_text(encoding="utf-8") == "keep\n"
    actions = uxr.apply_summaries(root, {"s1": ["- H1: yes"]})
    assert actions == ["replaced: interviews/s1-summary.md"]
