# Debug notes (branch `debug/opencode-batch`)

Environment: macOS (arm64), repo at commit `45cbe673`, Python 3.11.15 via `uv`,
local Homebrew Postgres 17, Ollama at `127.0.0.1:11434` with
`qwen3-embedding:4b` pulled.

## Install steps used

`uv sync --frozen --extra duckdb --extra dev` alone was not enough to collect
the suite:

- `tests/test_analysis_route_degraded.py`, `tests/test_bench_storage.py`, and
  `tests/test_bench_vector_types.py` failed collection with
  `ModuleNotFoundError: No module named 'asyncpg'`. Added `--extra postgres`.
- 41 run failures raised `ModuleNotFoundError: No module named 'unstructured'`.
  Added `--extra parse`. (The final measurement env was
  `--extra duckdb --extra dev --extra postgres --extra inductive --extra parse`.)
- `libmagic` was absent on this host. `test_http_ingest_file_is_binary_safe`
  failed with HTTP 415 because Unstructured classified `.bin` as `FileType.UNK`
  without libmagic. `brew install libmagic` made the test pass; `ci.yml` installs
  libmagic on macOS for the same reason. No repo change needed.
- A stale server (`PID 8270`, older checkout at `/Users/moliver/corpus-kb`,
  port 8010) was listening when the run started. CLI tests routed to it and
  failed with `A Corpus-KB server is listening, but it does not answer the
  identity protocol.` Stopping that process removed the failures. No repo change
  needed.

## Remaining failure (environment, not fixed)

### `tests/test_conftest_guards.py::test_superuser_probe_none_on_this_host_when_postgres_works`

RCA: `tests/conftest.py::_postgres_superuser_reason` connects with
`tests/research_db.py::SUPER_DSN`, which defaults to `postgres:postgres` on
`localhost:5432`. This host runs Homebrew Postgres with OS-user `moliver` as
superuser and no `postgres` role, so asyncpg raises
`InvalidAuthorizationSpecificationError`. The guard test only skips when
Postgres is unreachable, so it fails on a reachable but differently configured
server. Exporting the variables from `docs/DEVELOPMENT.md` (section "Local test
database") makes the test pass:

```bash
export POSTGRES_SUPERUSER="$(whoami)"
export POSTGRES_SUPERUSER_PASSWORD=""
export POSTGRES_USER="$(whoami)"
export POSTGRES_PASSWORD=""
export CORPUS_KB_DATABASE_URL="postgresql://$(whoami)@localhost:5432/corpus_kb_test"
```

The first three exports were not enough for the Postgres-backed tests:
`tests/research_db.py` reads `POSTGRES_USER`/`POSTGRES_PASSWORD`, so it tried to
create databases owned by `corpus_user` (`role "corpus_user" does not exist`).
The docs were updated in commit `1d3c8d82`.

## Postgres-gated tests not runnable on this host

With the exports above, the `requires_postgres` leg fails at schema apply with
`type "halfvec" does not exist`. The host has pgvector 0.5.0, which predates
`halfvec` (pgvector 0.7+). The 185 Postgres-gated tests therefore stay skipped
on this host. The `docs/DEVELOPMENT.md` update names the pgvector 0.7+ floor.
These tests are expected to run in CI, where the service image ships the right
extensions.

## Fixed in repo

- `tests/test_capability_probes.py::test_browser_tab_and_launchd_and_engine_probes`
  failed because `probe_launchd_daemon` reads
  `Path.home()/Library/LaunchAgents/com.corpuskb.server.plist`, and this host
  has that plist installed. The test only redirected `CORPUS_KB_STATE_DIR`, so
  the probe answered `present`. Fixed in commit `8b1a9bbf` by pointing `HOME`
  and `USERPROFILE` at `tmp_path` and pinning both `missing` and `present`.
- `docs/DEVELOPMENT.md` local test database recipe fixed in commit `1d3c8d82`.

## Test counts

| Stage | Result |
|---|---|
| Initial env (duckdb + dev only) | collection errors on 3 modules (asyncpg missing) |
| Added postgres + inductive | 88 failed, 7268 passed, 333 skipped (unstructured missing) |
| Added parse | 37 failed, 7357 passed, 295 skipped (stale server routed CLI tests) |
| Stopped stale server | 3 failed, 7391 passed, 295 skipped |
| Installed libmagic | 2 failed, 7392 passed, 295 skipped |
| After test fix (final run) | 1 failed, 7393 passed, 295 skipped (`test_conftest_guards` superuser probe, environment) |
