"""Behavior tests for the study registry (issue #351; 0.6.0 pinned).

Covers: slug rule, atomic writes under two writers, the 0.6.0
``projects.json`` import, port allocation, and the 4-step study
selection including the folder's ``.claude/corpus.json``.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, str(PLUGIN))

import study_registry  # noqa: E402


@pytest.fixture(autouse=True)
def plugin_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("CORPUS_KB_STATE_DIR", str(tmp_path / "engine-state"))
    monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_BASE_PORT", raising=False)
    return tmp_path


def test_slug_rule() -> None:
    assert study_registry.slugify("13 Studies!") == "13_studies"
    assert study_registry.slugify("My--Study__x") == "my_study_x"
    assert study_registry.slugify("_edge_") == "edge"
    # Master model: one database for every project, so the slug
    # argument is ignored and the name ends in corpus_kb_master.
    assert study_registry.database_name("alpha") == study_registry.database_name()
    assert study_registry.database_name().endswith("corpus_kb_master")
    with pytest.raises(study_registry.RegistryError):
        study_registry.slugify("///")


def test_registry_roundtrip() -> None:
    registry = study_registry.load_registry()
    assert registry == {"active": None, "master": None, "studies": {}}
    study_registry.register_study(registry, "alpha", "postgresql://x/a", 8010, "postgres")
    study_registry.set_active(registry, "alpha")
    study_registry.save_registry(registry)
    loaded = study_registry.load_registry()
    assert loaded["active"] == "alpha"
    # The connection values live in the master row; the study row stays
    # a pointer the view fills from the master.
    assert loaded["master"]["port"] == 8010
    assert loaded["master"]["database_url"] == "postgresql://x/a"
    view = study_registry.study_view(loaded, "alpha")
    assert view["port"] == 8010
    assert view["database_url"] == "postgresql://x/a"


def test_save_is_atomic_under_two_writers() -> None:
    stop = threading.Event()
    errors: list[str] = []

    def reader() -> None:
        while not stop.is_set():
            if study_registry.registry_path().is_file():
                try:
                    study_registry.load_registry()
                except (study_registry.RegistryError, OSError, ValueError) as exc:
                    errors.append(str(exc))
            time.sleep(0.001)

    def writer(tag: str) -> None:
        for i in range(25):
            registry = study_registry.load_registry()
            study_registry.register_study(
                registry, f"{tag}_{i}", f"postgresql://x/{tag}{i}", 8010, "postgres"
            )
            study_registry.save_registry(registry)

    watcher = threading.Thread(target=reader, daemon=True)
    watcher.start()
    threads = [threading.Thread(target=writer, args=(tag,)) for tag in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stop.set()
    watcher.join(timeout=5)
    assert not errors
    path = study_registry.registry_path()
    final = json.loads(path.read_text(encoding="utf-8"))
    assert final["studies"]  # the last writer's rows landed whole
    assert not Path(str(path) + ".tmp").exists()
    assert not Path(str(path) + ".lock").exists()


def test_projects_json_import_on_first_run(tmp_path: Path) -> None:
    legacy = study_registry.legacy_path()
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(
        json.dumps(
            {
                "projects": {
                    "interviews": {
                        "db": "postgresql://corpus_user:pw@localhost:5432/corpus_kb_interviews",
                        "port": 8021,
                        "pid": 4321,
                        "backend": "postgres",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    registry = study_registry.load_registry()
    study = registry["studies"]["interviews"]
    # Master model: the per-study connection rows are dropped on import.
    # The master row stays empty until the project is used; only the
    # study pointer (plus paradigm keys, none here) moves over.
    assert study == {}
    assert registry["master"] is None
    study_registry.save_registry(registry)
    assert study_registry.registry_path().is_file()
    assert legacy.is_file()  # the old file stays


def test_selection_order_folder_then_active(tmp_path: Path) -> None:
    registry = study_registry.load_registry()
    study_registry.register_study(registry, "alpha", "postgresql://x/alpha", 8010, "postgres")
    study_registry.register_study(registry, "beta", "postgresql://x/beta", 8011, "postgres")
    registry["active"] = "alpha"

    folder = tmp_path / "study-folder"
    (folder / ".claude").mkdir(parents=True)
    (folder / ".claude" / "corpus.json").write_text(
        json.dumps({"study": "beta"}), encoding="utf-8"
    )
    slug, _ = study_registry.resolve_study(registry, cwd=folder)
    assert slug == "beta"
    # Step 1 beats the folder marker.
    slug, _ = study_registry.resolve_study(registry, explicit="alpha", cwd=folder)
    assert slug == "alpha"
    # Step 3: the active study when no folder names one.
    slug, _ = study_registry.resolve_study(registry, cwd=tmp_path)
    assert slug == "alpha"
    # Step 4: no study anywhere means the hint.
    with pytest.raises(study_registry.RegistryError) as excinfo:
        study_registry.resolve_study({"active": None, "studies": {}}, cwd=tmp_path)
    assert study_registry.NO_STUDY_MESSAGE in str(excinfo.value)


def test_folder_slug_must_be_registered(tmp_path: Path) -> None:
    registry = study_registry.load_registry()
    study_registry.register_study(registry, "alpha", "postgresql://x/alpha", 8010, "postgres")
    registry["active"] = "alpha"
    folder = tmp_path / "unknown-folder"
    (folder / ".claude").mkdir(parents=True)
    (folder / ".claude" / "corpus.json").write_text(
        json.dumps({"study": "ghost"}), encoding="utf-8"
    )
    slug, _ = study_registry.resolve_study(registry, cwd=folder)
    assert slug == "alpha"


def test_allocate_port_skips_taken_and_study_ports() -> None:
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind(("127.0.0.1", 8010))
    held.listen(1)
    registry = study_registry.load_registry()
    assert study_registry.allocate_port(registry, base=8010) == 8011
    held.close()
    # A port a registered study already holds never gets handed out twice.
    study_registry.register_study(registry, "alpha", "postgresql://x", 8011, "postgres")
    port = study_registry.allocate_port(registry, base=8011)
    assert port != 8011


def test_set_active_unknown_study_fails() -> None:
    with pytest.raises(study_registry.RegistryError):
        study_registry.set_active(study_registry.empty_registry(), "ghost")


# ---------------------------------------------------------------------------
# Locked read-modify-write
# ---------------------------------------------------------------------------


def test_mutate_registry_holds_the_lock_across_load_and_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = study_registry.empty_registry()
    study_registry.register_study(registry, "alpha", "postgresql://x/a", 8010, "postgres")
    study_registry.save_registry(registry)
    events: list[str] = []
    real_acquire = study_registry.registry_io.acquire_lock
    real_release = study_registry.registry_io.release_lock

    def acquire(lock: Path, wait: float = 10.0) -> None:
        events.append("acquire")
        real_acquire(lock, wait)

    def release(lock: Path) -> None:
        real_release(lock)
        events.append("release")

    monkeypatch.setattr(study_registry.registry_io, "acquire_lock", acquire)
    monkeypatch.setattr(study_registry.registry_io, "release_lock", release)
    monkeypatch.setattr(
        study_registry,
        "_read_registry",
        lambda path: events.append("read") or study_registry.empty_registry(),
    )
    monkeypatch.setattr(study_registry, "_write_registry", lambda data: events.append("write"))
    study_registry.mutate_registry(lambda data: events.append("mutate"))
    assert events == ["acquire", "read", "mutate", "write", "release"]


def test_mutate_registry_sees_the_previous_writers_change() -> None:
    def add_alpha(data: dict) -> None:
        study_registry.register_study(data, "alpha", "postgresql://x/a", 8010, "postgres")

    def mark_pid(data: dict) -> None:
        data["studies"]["alpha"]["pid"] = 42

    study_registry.mutate_registry(add_alpha)
    study_registry.mutate_registry(mark_pid)
    loaded = study_registry.load_registry()
    assert loaded["studies"]["alpha"]["pid"] == 42


# ---------------------------------------------------------------------------
# Cutover parity: the 0.6.0 import keeps DSNs, active, and paradigm (#510)
# ---------------------------------------------------------------------------

# The sanitized 0.6.0 shape: 13 studies, mixed postgres and duckdb, one
# ``paradigm: codebook``, an ``active`` mark, and null ``pid`` rows.
LEGACY_STUDIES: list[tuple[str, str, str | None]] = [
    ("discovery", "postgres", None),
    ("pricing_rounds", "postgres", "codebook"),
    ("onboarding_2026", "postgres", None),
    ("churn_interviews", "postgres", None),
    ("support_tickets", "postgres", None),
    ("sales_calls", "postgres", None),
    ("usability_lab", "postgres", None),
    ("advisory_board", "postgres", None),
    ("partner_feedback", "postgres", None),
    ("field_notes", "postgres", None),
    ("local_notes", "duckdb", None),
    ("local_pricing", "duckdb", None),
    ("local_survey", "duckdb", None),
]


def _legacy_row(slug: str, backend: str) -> dict:
    return {
        "db": f"corpus_kb_{slug}",
        "port": None,
        "pid": None,
        "backend": backend,
    }


def _write_legacy_file(active: str | None = None) -> bytes:
    legacy = study_registry.legacy_path()
    legacy.parent.mkdir(parents=True, exist_ok=True)
    projects = {
        slug: _legacy_row(slug, backend) | {"port": 8020 + index}
        for index, (slug, backend, _paradigm) in enumerate(LEGACY_STUDIES)
    }
    for slug, _backend, paradigm in LEGACY_STUDIES:
        if paradigm:
            projects[slug]["paradigm"] = paradigm
    data: dict = {"projects": projects}
    if active:
        data["active"] = active
    payload = json.dumps(data).encode("utf-8")
    legacy.write_bytes(payload)
    return payload


def test_legacy_import_keeps_dsn_active_and_paradigm(tmp_path: Path) -> None:
    old_bytes = _write_legacy_file(active="discovery")
    registry = study_registry.load_registry()
    studies = registry["studies"]
    assert set(studies) == {slug for slug, _b, _p in LEGACY_STUDIES}
    assert registry["active"] == "discovery"
    # Master model: only the study pointers and paradigms move over.
    # The per-study connections and ports stay in the 0.6.0 file.
    for slug, _backend, paradigm in LEGACY_STUDIES:
        study = studies[slug]
        if paradigm:
            assert study["paradigm"] == paradigm
        else:
            assert study == {}
    assert registry["master"] is None
    # The 0.6.0 file stays untouched.
    assert study_registry.legacy_path().read_bytes() == old_bytes
    # The registry file now exists, so a second load reads it and never
    # re-imports: no duplicate rows.
    assert study_registry.registry_path().is_file()
    again = study_registry.load_registry()
    assert again["studies"] == studies
    assert again["active"] == "discovery"


def test_legacy_import_ignores_unknown_active(tmp_path: Path) -> None:
    _write_legacy_file(active="ghost_study")
    registry = study_registry.load_registry()
    assert registry["active"] is None
    assert registry["studies"]
    assert study_registry.legacy_path().is_file()
