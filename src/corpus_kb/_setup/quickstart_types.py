"""Shared types and config readers for the quickstart step machine.

The dataclasses every collaborator speaks, the honest step states, the
config-block readers, and the reranker copy. The runner lives in
``quickstart.py``; the storage routes beside it; the CLI wiring in
``cli_quickstart.py``. This module imports NO asyncpg-adjacent module
at run time, so the DuckDB route (a no-``[postgres]`` target) loads it
freely.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from corpus_kb._setup.schema_apply import SchemaApplyResult

STATE_OK = "OK"
STATE_SKIP = "SKIP"
STATE_FIX = "FIX"
STATE_FAIL = "FAIL"

RERANKER_HEADER = "Ollama has no rerank endpoint, so qwen3-reranker models cannot run there."
RERANKER_SERVE = "Serve the GGUF with llama-server, then point reranking.base_url at it:"
LLAMA_SERVER_HINT = "  llama-server -hf Mungert/Qwen3-Reranker-4B-GGUF --port 8011"

#: The postgres step's failure hints, with and without Docker (issue #364
#: added the environment-variable mention to the no-Docker pair).
DOCKER_HINTS = (
    "Docker is available: run `corpus-kb setup` to start the compose stack,",
    "then re-run `corpus-kb quickstart`.",
)
NO_DOCKER_HINTS = (
    "Install Postgres, pass --dsn, or run `corpus-kb setup` with Docker.",
    "To provision a missing role/database, pass --superuser-dsn or set CORPUS_KB_SUPERUSER_DSN.",
)


@dataclass
class StepResult:
    """One step's honest outcome; ``extra`` lines print under ``detail``.

    ``gates_exit`` is False for the preflight report lines: they state
    what the probes saw, while the postgres/models steps decide the run.
    """

    name: str
    state: str
    detail: str
    extra: tuple[str, ...] = ()
    gates_exit: bool = True


@dataclass
class DsnParts:
    """The five fields quickstart needs from a connection string."""

    user: str
    password: str
    host: str
    port: int
    database: str


@dataclass
class PgProbe:
    """One DSN probe outcome; the flags drive quickstart's resolution.

    ``database_missing`` means the SERVER answered but the named
    database does not exist; ``auth_failed`` means the role is missing
    or the password is wrong. Both are provisionable states.
    """

    ok: bool
    detail: str
    database_missing: bool = False
    auth_failed: bool = False


@dataclass
class QuickstartOptions:
    """The CLI flags of one quickstart run.

    ``backend`` is resolved before the runner starts (explicit config
    wins, else one prompt with duckdb as the default).
    """

    dsn: str | None = None
    superuser_dsn: str | None = None
    no_write: bool = False
    pull_models: bool = True
    json_output: bool = False
    backend: str = ""


OllamaGet = Callable[[str, str], Awaitable[tuple[int, dict[str, object]] | None]]
PgProbeFn = Callable[[str], Awaitable[PgProbe]]
ProvisionFn = Callable[[str, DsnParts], Awaitable[str]]
ApplySchemaFn = Callable[[str], Awaitable["SchemaApplyResult"]]
PullFn = Callable[[str], int]
DoctorFn = Callable[[dict[str, object]], Awaitable[int]]


@dataclass
class QuickstartDeps:
    """Collaborators behind callables; real implementations in cli_quickstart."""

    config: dict[str, object]
    ollama_get: OllamaGet
    pg_probe: PgProbeFn
    docker_available: Callable[[], bool]
    provision: ProvisionFn
    apply_schema: ApplySchemaFn
    write_dsn: Callable[[str], str]
    pull_model: PullFn
    run_doctor: DoctorFn
    set_env_dsn: Callable[[str], None]


class RouteRunner(Protocol):
    """The runner surface the routes use (structural, so no import edge).

    Members mirror the runner's private collaborators on purpose: the
    routes are the runner's own split halves, not outside callers.
    """

    outcome: QuickstartOutcome
    _opts: QuickstartOptions
    _deps: QuickstartDeps
    _adopted: str | None
    _adopted_backend: str
    _superuser_dsn: str | None

    @property
    def _configured(self) -> str: ...

    def _add(
        self,
        name: str,
        state: str,
        detail: str,
        extra: tuple[str, ...] = (),
        *,
        gates_exit: bool = True,
    ) -> None: ...

    async def _preflight_ollama(self) -> None: ...

    async def _step_models(self) -> None: ...

    async def _step_doctor(self) -> None: ...


@dataclass
class QuickstartOutcome:
    """Every step result plus the adopted DSN and the exit code."""

    steps: list[StepResult] = field(default_factory=list)
    adopted_dsn: str | None = None
    exit_code: int = 0


def cfg_str(value: object, key: str, default: str = "") -> str:
    """Read a string key from a config block (or return the default)."""
    if not isinstance(value, dict):
        return default
    found = value.get(key, default)
    return found if isinstance(found, str) else default


def cfg_dict(value: object, key: str) -> dict[str, object]:
    """Read a nested config block (or an empty dict)."""
    if not isinstance(value, dict):
        return {}
    found = value.get(key)
    return found if isinstance(found, dict) else {}


def runtime_dsn(config: dict[str, object]) -> str:
    """The configured DSN (load_config already merged the env override)."""
    dsn = cfg_str(cfg_dict(config, "database"), "connection_string")
    if not dsn:
        raise ValueError("No database.connection_string in the config (or CORPUS_KB_DATABASE_URL)")
    return dsn


def choose_backend(config: dict[str, object], prompt: Callable[[], str]) -> str:
    """Quickstart's storage backend: what the user wrote wins, else one prompt.

    The ``CORPUS_KB_DATABASE_BACKEND`` environment override and an
    explicit ``database.backend`` in the user's config.yaml decide
    first. A config that names only a connection string routes by its
    shape (a ``duckdb:`` DSN means DuckDB, anything else Postgres).
    When the user wrote NOTHING for storage, quickstart asks once —
    and duckdb, the no-Docker local file, is the suggested answer
    (perf program W1-a item 5).
    """
    import os

    env_backend = os.environ.get("CORPUS_KB_DATABASE_BACKEND", "")
    if env_backend:
        return env_backend
    block = cfg_dict(config, "database")
    written = _user_database_keys()
    if "backend" in written:
        return cfg_str(block, "backend", "postgres")
    if "connection_string" in written:
        dsn = cfg_str(block, "connection_string")
        return "duckdb" if dsn.startswith("duckdb:") else "postgres"
    answer = (prompt() or "").strip().lower()
    return "postgres" if answer.startswith("p") else "duckdb"


def _user_database_keys() -> set[str]:
    """The database keys the USER's config file actually names.

    ``load_config`` merges defaults, so the merged block cannot tell an
    explicit choice from the shipped default; this reads the discovered
    user file (``config_file_path``; never the packaged copy).
    """
    import yaml

    from corpus_kb.config import config_file_path

    path = config_file_path()
    if path is None:
        return set()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return set()
    database = raw.get("database") if isinstance(raw, dict) else None
    return set(database) if isinstance(database, dict) else set()


def model_present(present: set[str], model: str) -> bool:
    """Whether Ollama lists ``model`` (a tagless name matches any tag)."""
    if model in present:
        return True
    if ":" not in model:
        return any(name.split(":", 1)[0] == model for name in present)
    return False


def reranker_note(model: str) -> tuple[str, ...]:
    """The honest reranker lines: Ollama cannot serve it; llama-server can."""
    return (f"{RERANKER_HEADER} ({model})", RERANKER_SERVE, LLAMA_SERVER_HINT)
