"""Regression scan: no test harness may pin the CI service image roles.

The Postgres test legs read their roles and hosts from POSTGRES_* /
CORPUS_KB_DATABASE_URL (storage portability program rule 20, the
tests/research_db.py contract). A hardcoded ``corpus_user`` credential or
``OWNER corpus_user`` DDL in a live harness makes that module fail on every
server whose roles differ (the CI image builds corpus_user as its
superuser; a Homebrew local server has none).

This scan pins the class. Allowed files carry ONLY offline usages: env-read
fallback defaults (the CI image defaults), assertion strings, mock configs,
env-injection fixtures, and connect-refusal probes. A live harness that
starts pinning roles again shows up here as a failure naming its file.
"""

from __future__ import annotations

import re
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

_URL_PATTERN = re.compile(r"postgresql://corpus_user:[^\"')\s]*@")
_OWNER_PATTERN = re.compile(r"\bOWNER corpus_user\b")

#: Files whose remaining matches are verified offline (fallback defaults,
#: assertion strings, mock configs, env injection, refusal probes).
ALLOWED_OFFLINE: dict[str, str] = {
    "conftest.py": "env-first fallback default in _postgres_dsn/pg_pool",
    "research_db.py": "docstring prose naming the CI image role",
    "test_migrations.py": "env-first fallback default in _dsn()",
    "test_master_claims.py": "env-first fallback defaults",
    "test_ingest.py": "env-first fallback default",
    "test_table_contracts.py": "env-first fallback default",
    "test_document_content_sha.py": "env-first fallback default",
    "test_graph_read_your_writes.py": "env-first fallback default",
    "test_living_corpus_arc.py": "env-first fallback default mirroring conftest pg_pool",
    "test_storage_gateway.py": "offline string parse + fallback-default pin",
    "test_doctor_journey.py": "mock config connection strings",
    "test_doctor_json.py": "mock config connection string",
    "test_dead_config_keys.py": "setup_steps mock dsn argument",
    "test_config_ontology_caches.py": "setup_steps mock dsn argument",
    "test_setup_command.py": "expected-output assertion string",
    "test_quickstart.py": "compose-port expectation strings with mocked servers",
    "test_installer.py": "unit tests over fake DSNs and dead ports",
    "test_cli_doctor.py": "expected-output assertion strings",
    "test_cli_store.py": "connect-refusal probe on port 1",
    "test_cli_migrate.py": "dsn_role() unit literal",
    "test_cli_research_ingest.py": "monkeypatch env injection",
    "test_f3_fixes.py": "env/config precedence fixtures",
    "test_es_sqlite_backend.py": "env-injected config strings",
    "test_demo_upload_doctor_routes.py": "monkeypatch env injection",
    "test_llamaindex_backend.py": "construction-level config with fake modules",
    "test_llamaindex_backend_seam.py": "seam construction with fake modules",
    "test_projection_catchup_symmetry.py": "refusal probe + monkeypatch env injection",
}


def _scan() -> list[str]:
    """Files carrying a pinned role that are not on the allowed map."""
    offenders: list[str] = []
    for path in sorted(TESTS_DIR.glob("*.py")):
        if path.name in ALLOWED_OFFLINE or path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        hits = _URL_PATTERN.findall(text) + _OWNER_PATTERN.findall(text)
        if hits:
            offenders.append(path.name)
    return offenders


def test_no_test_harness_pins_the_ci_service_image_roles() -> None:
    offenders = _scan()
    assert offenders == [], (
        "These test files hardcode the CI service image roles "
        "(corpus_user) instead of riding the env-derived research_db "
        "contract (program rule 20): "
        + ", ".join(offenders)
        + ". Live harnesses must derive DSNs and owners from POSTGRES_* / "
        "CORPUS_KB_DATABASE_URL; if the usage is offline, add the file to "
        "ALLOWED_OFFLINE with the reason."
    )


def test_allowed_files_stay_offline() -> None:
    """An allowed file that gains a NEW live-shaped usage is a ratchet break.

    The allowed set may not grow beyond its pinned ceiling, so a fixed file
    cannot silently reintroduce the class under allowlist cover.
    """
    ceilings: dict[str, int] = {
        "conftest.py": 2,
        "research_db.py": 1,
        "test_migrations.py": 1,
        "test_master_claims.py": 2,
        "test_ingest.py": 1,
        "test_table_contracts.py": 1,
        "test_document_content_sha.py": 1,
        "test_graph_read_your_writes.py": 1,
        "test_living_corpus_arc.py": 1,
        "test_storage_gateway.py": 2,
        "test_doctor_journey.py": 2,
        "test_doctor_json.py": 1,
        "test_dead_config_keys.py": 1,
        "test_config_ontology_caches.py": 1,
        "test_setup_command.py": 1,
        "test_quickstart.py": 2,
        "test_installer.py": 3,
        "test_cli_doctor.py": 2,
        "test_cli_store.py": 1,
        "test_cli_migrate.py": 1,
        "test_cli_research_ingest.py": 1,
        "test_f3_fixes.py": 3,
        "test_es_sqlite_backend.py": 1,
        "test_demo_upload_doctor_routes.py": 1,
        "test_llamaindex_backend.py": 1,
        "test_llamaindex_backend_seam.py": 1,
        "test_projection_catchup_symmetry.py": 2,
    }
    assert set(ceilings) == set(ALLOWED_OFFLINE), "ceiling map drifted from ALLOWED_OFFLINE"
    for name, ceiling in ceilings.items():
        text = (TESTS_DIR / name).read_text(encoding="utf-8")
        hits = len(_URL_PATTERN.findall(text)) + len(_OWNER_PATTERN.findall(text))
        assert hits <= ceiling, (
            f"{name} gained pinned-role usages ({hits} > {ceiling}); "
            "derive them from the env contract instead"
        )
