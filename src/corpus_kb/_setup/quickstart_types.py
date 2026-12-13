"""Shared types and config readers for the quickstart step machine.

Imports NO asyncpg-adjacent module at run time, so the DuckDB route
loads it freely.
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

    ``gates_exit`` is False for the report lines (the two preflights and
    models): they state what the probes saw. A models FAIL is a degrade,
    not a crash. The database-stage steps decide the run's exit.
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
    """The CLI flags of one quickstart run (backend resolved upstream)."""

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
EnsureExtensionsFn = Callable[[str, DsnParts], Awaitable[str]]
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
    #: The pgvector pre-grant via the superuser DSN (#534 D3); None = DuckDB.
    ensure_extensions: EnsureExtensionsFn | None = None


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


def _backend_from_dsn(dsn: str) -> str | None:
    """Infer backend from an explicit DSN or bare ``.duckdb`` file path."""
    lower = dsn.strip().lower()
    if lower.startswith("duckdb:") or lower.endswith(".duckdb"):
        return "duckdb"
    return "postgres" if lower.startswith(("postgres://", "postgresql://")) else None


def choose_backend(
    config: dict[str, object], prompt: Callable[[], str], *, dsn: str | None = None
) -> str:
    """Resolve storage backend: --dsn, env vars, user config, else prompt."""
    import os

    if dsn:
        by_flag = _backend_from_dsn(dsn)
        if by_flag is not None:
            return by_flag
        print("Cannot detect storage backend from --dsn.")
    env_backend = os.environ.get("CORPUS_KB_DATABASE_BACKEND", "").strip().casefold()
    if env_backend:
        return env_backend
    env_dsn = os.environ.get("CORPUS_KB_DATABASE_URL", "").strip()
    if env_dsn:
        by_env = _backend_from_dsn(env_dsn)
        if by_env is not None:
            return by_env
    block = cfg_dict(config, "database")
    written = _user_database_keys()
    if "backend" in written:
        return cfg_str(block, "backend", "postgres")
    if "connection_string" in written:
        return _backend_from_dsn(cfg_str(block, "connection_string")) or "postgres"
    answer = (prompt() or "").strip().lower()
    return "postgres" if answer.startswith("p") else "duckdb"


def _user_database_keys() -> set[str]:
    """The database keys the user's config file actually names."""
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
