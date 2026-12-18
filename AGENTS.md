# Corpus-KB Agent Instructions

## Repository Layout (read first)

Single source tree; **all new code goes in `src/corpus_kb/`**. Commands below run from the repo root.

- `src/corpus_kb/` — active Python package (packaged default config at `src/corpus_kb/config.yaml`)
- `tests/` — root-level pytest suite
- `config.yaml` — root runtime config
- `src/corpus_kb/migrations/` — idempotent SQL migrations
- `scripts/` — live gate/tooling scripts: schema parity, size/warning ratchets, coverage floor, UI licenses/E2E, generators, benchmarks; only `install.py` is a deprecation shim (see CLI)
- `src/corpus_kb/_setup/` — installer, migration runner, config validator
- `ui_src/` — TypeScript SPA source (React 19 + `antd` 6, `pnpm`)
- `src/corpus_kb/ui_dist/` — built SPA assets served at `/app/`

## Quick Reference

```bash
pip install -e ".[dev]"                          # install (editable)
ruff check src/ tests/                           # lint (ruff — NOT flake8/black)
ruff format --check src/ tests/
pyright src/                                     # type-check (pyright — NOT mypy; basic mode per pyrightconfig.json)
python src/corpus_kb/_setup/validate_configs.py  # validate MCP configs pre-push
python scripts/schema_parity_gate.py             # schema parity, both migration sets (sqlglot, static; poe schema-parity)
python src/corpus_kb/_setup/validate_profiles.py # profile gate: schema + strategy/template/seeds cross-refs (poe validate-profiles)
python -m pytest tests/ -v --tb=short --durations=10   # tests (Ollama up, qwen3-embedding:4b pulled)
pytest --cov=corpus_kb --cov-report=term-missing      # coverage
```

## CLI

`corpus-kb` → `corpus_kb.cli:app`:

```bash
corpus-kb setup --dry-run   # preview (docker compose, database, migrations, models)
corpus-kb setup             # apply
corpus-kb doctor            # read-only diagnostics
corpus-kb start --transport http --port 8010
```

Old `scripts/install.py` is a deprecation shim delegating to `corpus_kb._setup.install`.

## Toolchain

Build: setuptools (not hatch/poetry), packages in `src/`. Lint/type-check tools: see Quick Reference.

## CI (`.github/workflows/ci.yml`)

The CI gate set: lint (ruff), type-check (pyright), config and profile validation, and a dependency audit. Duplication and size ceilings, generated-artifact drift, and UI build + Playwright smoke run on every PR. Cross-OS legs (ubuntu/windows/macos) run `python -m pytest tests/` from the repo root with Ollama up. A ceiling caps `pytest_warnings`, and separate jobs check the plugin manifest and plugin tests. A path filter arms the live-Ollama legs only when the source paths they cover change. Each gate has a `poe` target and an enforcement-map row. The authoritative map lives in `docs/research/harness-zero-drift-program.md`. Check that map when you add a gate, not this summary.

Ollama install per OS (exact commands + rationale in ci.yml comments). Ubuntu: official install script (reliable). macOS: `brew install ollama` (install script fails on runners). Windows: `OllamaSetup.exe /S` + 120s timeout + `continue-on-error: true` (installer often hangs → degraded zero-vector mode).

A path gate decides when the legs install and pull Ollama models. The `changes` job (dorny/paths-filter) runs this gate. The gate opens when the PR touches ci.yml, `src/corpus_kb/rag/**`, `projections/research/_embed.py`, both config.yamls, `config.py`, or `pyproject.toml`. It also opens on the warning-ratchet script and baselines. The covered test modules carry the `ollama` pytest marker. When the gate is closed, the three test legs run pytest with `-m "not ollama"`. The marked modules stay deselected. ui-e2e skips the Ollama install/pull/verify steps. The coverage gates short-circuit green: the reduced suite cannot be compared with the floor. When the gate is open, the legs run the full suite with models. The warning-ratchet job runs on every PR. When the gate is closed, it short-circuits green before any Ollama install, behind a notice step. When the gate is open, it runs the full models-up suite against the `pytest_warnings` ceiling. Warning enforcement on non-rag PRs is relaxed by owner decision 2026-11-22.

Windows fixes: `python-magic-bin` (libmagic DLL for the `magic` module in unstructured; fixes access-violation crash). `continue-on-error` on Ollama install/pull/verify. `timeout-minutes: 30` on the ubuntu test leg, `40` on windows/macos (hung Ollama connects; PR #189 raised the ubuntu cap with suite-run rationale).

The release chain sits outside ci.yml. `tag-release.yml` fires on a pushed `v[0-9]*` tag, or on a manual dispatch. It checks its guards and creates the GitHub Release with the `RELEASE_PAT` secret. The release event then starts two workflows. `release.yml` publishes to TestPyPI or PyPI per the version shape. `changelog.yml` opens a bot PR into master. Tag rule: package tags are `v<semver>` cut on master. Merge develop into master before cutting a tag. The tag push runs the workflow copy saved on the tagged commit. Until that merge lands, a tag push does nothing. The tag version must equal the `pyproject.toml` version. A dispatch run is a dry run by default. The full runbook with commands and failure signatures is in docs/ADMIN.md (Release path).

## Repo Structure & Ownership

All active code under `src/corpus_kb/`:

- `cli/` — Typer CLI package (`cli/__init__.py` holds the app; `cli_*.py` command modules).
- `server_wiring.py` — async startup: HTTP, socket, MCP, projections.
- `config.py` — config loader, env overrides, packaged-default fallback.
- `ontology.py` — ontology loader + Pydantic model.
- `partitioning.py` — unstructured partition wrapper.
- `chunking/` — shared chunk primitives (`unstructured_chunker.py`, `hierarchy*.py`); strategy chunking lives in `ingestion/strategies/`: `code.py` + `ast_chunks.py` (tree-sitter AST behind the optional `[code]` extra), `markdown_sections.py` (heading boundaries), `default.py` (unstructured partition + `chunk_elements`).
- `storage/` — `SqlGateway` seam (`gateway.py`: `PostgresGateway` thin wrapper, `DuckDbGateway` single-writer file driver); graph stores `PostgresGraphStore` (asyncpg + RLS), `AgeGraphStore`, `DuckDbGraphStore`, `LlamaIndexPostgresBackend`, `RagBackend` Protocol. Engine = `database.backend` (`postgres` default, `duckdb` local single-user); guide `docs/STORAGE-BACKENDS.md`, DuckDB mirrors in `migrations_duckdb/`.
- `rag/` — `OllamaEmbedder` (SHA256 cache, zero-vector fallback), `PgmlEmbedder`, `Reranker`. Hybrid lexical+vector search is SQL-side (`corpus.rrf_fusion`, migration 006) via `handlers/query_handler.py` (`QueryHandler`) + `research/retrieval.py`; no `HybridSearcher` class. Late chunking: `embedders/late_chunk.py` + `late_chunk_core.py` (full-doc forward pass, chunk-span pooling), gated by `embedder_selection.py` (`embedding.late_chunking` + `latechunk` extra + `qwen3-embedding*` model); pooled fallback recorded as `embedding_mode`/`embedding_note` in the ingest result.
- `ingestion/` — pluggable strategy registry, the ONE pipeline seam: `base.py` (`ChunkPlan`, `validate_plan`), `registry.py` (explicit > config map > detection > default). `strategies/` holds the built-ins: `default`, `pptx_structure` (slide-level), `transcript`, `web_structure` (heading-section), `code`, `markdown_sections`, `survey`, `textbook`. Third-party plugins join through an entry-point group.
- `profiles/` — one authored YAML per corpus; blocks support `validate:` and `calibrate:` (guide `docs/research/HARNESS-PLAYBOOKS.md`). The calibrate sweep (#211) scores a family of up to eight query-time recipe candidates, Holm-corrected. Outcomes are `success`, `no_significant_winner`, and `insufficient_data`; only `success` writes the lock. Issue #187's single-candidate gap is closed. The author → measure → apply walk-through is `docs/VALIDATION.md`.
- `web/` — website ingestion: `fetch.py` (httpx + robots.txt + size/content-type caps + same-domain BFS crawl), `metadata.py` (OG/Twitter/JSON-LD/canonical), `sections.py` (element→section chunking), `settings.py` (`web:` config → `WebFetchConfig`). Entry: `tools/ingest_url_tools.py` (`ingest_url`; MCP/HTTP/socket/CLI `ingest-url`).
- `tools/` — MCP tools; `ingest_common.py` = pipeline orchestrator (partition → chunk → embed → extract → store); `ingest_tools.py` = thin MCP wrapper.
- `extraction/` — pluggable ontology extractor: `protocol.py`; backends `regex_backend.py`, `langextract_backend.py`, `pgml_backend.py`, `gliner_backend.py` (GLiNER2 NER), `relex_backend.py` (GLiNER-Relex relations), `ml_backend.py` (mode-gated composite). Selectable `extraction.backend` values, registry `EXTRACTION_BACKENDS` in `extraction/__init__.py`: `regex`, `langextract`, `pgml`, `gliner`, `ml`. Relation cap `MAX_RELATIONS_PER_CHUNK = 10` lives in `langextract_backend.py`.
- `_setup/` — `install.py` (full-stack installer), `migrate.py`, `validate_configs.py`, `check_ci.py`.
- `migrations/` — numbered idempotent SQL migrations, applied in order by `_setup/migrate.py`; destructive steps carry `rollback_*.sql` mirrors. See the directory for the current set — do not hard-code counts. DuckDB mirrors live in `migrations_duckdb/` (own numbering); `poe schema-parity` gates parity between the sets.
- `config/ontology.yaml` — entity/relation type vocabulary.
- `mcp-configs/` — per-editor MCP configs (`claude-code.json`, `cursor.json`, `codex.json`, all legacy `"mcpServers"` key). Root `opencode.json` (OpenCode) uses the `"mcp"` key — **never `mcpServers` in OpenCode format**. Configs launch the MCP stdio server (`mcp_server.py`, `corpus-kb --transport stdio`); `validate_configs.py` checks their consistency.

## Import Convention (IMPORTANT)

Absolute package imports everywhere under `src/corpus_kb/` (e.g. `from corpus_kb.config import load_config`). Tests use absolute `from corpus_kb.xxx` (pytest top-level modules cannot use relative imports — intentional). No `from src.` imports — everything is `corpus_kb.*`.

## Data Model Conventions

- Internal models are `@dataclass`, not `pydantic.BaseModel` (`utils/models.py`); exception: `Ontology` (`ontology.py`, Pydantic validation).
- Every file: `from __future__ import annotations`. **No `type: ignore`. No `Any` where a real type works.** Python 3.11.5+ only.
- 250-line soft limit on source files — split past it.
- TypeScript (`ui_src/`) mirrors these rules: 250-line soft limit, no `any`, no `@ts-ignore`. Plain English strings live in `ui_src/src/strings/en.json`; `pytest -m ste` checks them.

## Test Conventions

- TDD for new features; `tests/` mirrors `src/corpus_kb/`.
- Integration tests mock Ollama (`OllamaEmbedder` catching `ConnectionError` → zero-vector fallback); suite degrades gracefully without Ollama.
- Needs `pip install -e .` (no `sys.path` hacks). `pytest-asyncio` dev dep; `asyncio_mode = "auto"` in `pyproject.toml`.
- Config-validation tests: `tests/test_validate_configs.py`, importing `src/corpus_kb/_setup.validate_configs` directly.
- LangExtract fixtures: SHA256-keyed JSONL in `tests/fixtures/langextract_recorded/` (deterministic CI, no live LLM calls).
- `conftest.py`: `pg_pool` (asyncpg pool) + `graph_store` fixtures; Postgres tests marked `@pytest.mark.asyncio`.

## Env Var Overrides

Runtime overrides of `config.yaml`, auto-merged by `corpus_kb.config.load_config()` (priority: env var > CLI flag > config.yaml):

| Variable | Config key |
|---|---|
| `CORPUS_KB_DATABASE_URL` | `database.connection_string` |
| `CORPUS_KB_EMBEDDING_MODEL` | `embedding.model` |
| `CORPUS_KB_EMBEDDING_DIMENSIONS` | `embedding.dimensions` |
| `CORPUS_KB_OLLAMA_HOST` | `embedding.base_url` |
| `CORPUS_KB_GRAPH_BACKEND` | `graph.backend` |
| `CORPUS_KB_PORT` | `server.port` |

Full table: `docs/ADMIN.md` (Environment variables). Code truth: `corpus_kb.config.KNOWN_CORPUS_KB_ENV_VARS` — that registry is definitive when counts drift; `corpus-kb doctor` warns on set-but-unread `CORPUS_KB_*` vars. Every `CORPUS_KB_*` var must be consumed — no dead mappings. Ingestion/extraction config is `config.yaml` only: `ingestion.strategies`, `ingestion.default`, `extraction.backend`, `extraction.gliner.*`, `retrieval.exclude_degraded` (current v2 keys; `search.*` stays as an accepted legacy alias) — no env override; guide `docs/INGESTION.md` (Ingestion strategies section).

Config-default lockstep (issue #246): `get_default_config()` and the PACKAGED `src/corpus_kb/config.yaml` must agree leaf-for-leaf. Any new or changed default lands in both files in the same PR. Enforced by `poe validate-configs` (skips where `corpus_kb` is not importable) plus `tests/test_config_lockstep.py`; the root `config.yaml` is a user-owned runtime file and is exempt.

## GraphStore Pattern (new backends)

Contract: abstract `GraphStore` in `storage/graph_store.py`; subclass it and implement all `@abstractmethod` methods (all async). Reference implementations: `PostgresGraphStore` (asyncpg + RLS, recursive CTE BFS), `AgeGraphStore` (Apache AGE openCypher `MATCH` when `graph.backend: age`). **Do not modify MCP graph tools** — they call the interface, not the implementation.

`PostgresGraphStore`: transactional writes via `@asynccontextmanager transaction()` (all graph writes atomic). Provenance tables (documents, chunks) with FK enforcement. Batch ops (`batch_add_entities`, `batch_add_relations`) with application-level validation.

## Branch & Commit Conventions

- Branches (gitflow, enforced on PRs by `.github/workflows/branch-validate.yml`): `(feature|bugfix|hotfix|docs|chore|release)/<slug>`. Slug = alphanumeric characters + hyphens (`[-a-zA-Z0-9]+`; no dots, no underscores). `renovate/*` (dependency bot, `.github/renovate.jsonc`) allowed with any slug. Bare integration heads are also valid: `develop` and `master` PRs carry GitFlow merges between the protected branches. Protected: `master`, `develop`.
- Commits: conventional prefixes, enforced by `.github/workflows/commit-validate.yml`. The enforced rule: `(feat|fix|docs|chore|test|refactor|perf)(scope)?: <text>` — at least one character after the colon. The prefix rule applies to each commit's subject line only. Bodies and footers are exempt from the prefix rule; the 10–500 character length limit still applies to every non-blank line of an authored commit message; squash-generated commit bodies are exempt (GitHub builds them from the PR description). Blank lines and `Co-authored-by:`-style footers are skipped, as are squash bullet lines that start with `* ` or `- `, and squash-merge subjects ending in ` (#<PR number>)` (GitHub generates those from the PR title at merge time). Convention, not CI: capitalization is free; lowercase after the colon is the common recent practice.
- Safe prefixes: `feat|fix|docs|chore|test|refactor|perf`. Avoid `build:`, `ci:`, `style:`.

## Zero-Drift Program Standards (BINDING for all future work)

Defined in [docs/research/harness-zero-drift-program.md](docs/research/harness-zero-drift-program.md) (CI enforcement map there). Any plan, by any agent or human, MUST follow them; violating plans are amended before implementation. If a rule blocks legitimate work, change the rule in the program document first — never route around it silently.

1. **One operation, one handler, many surfaces.** Shared handler in `src/corpus_kb/tools/`; CLI/HTTP/socket/MCP are thin adapters. Never a second pipeline for the same operation.
2. **Registry-first updates.** Update the parity catalogue (`tests/test_surface_parity_deep.py`) and/or `surface_registry.py` FIRST, then the handler, then regenerate via `poe gen` (`gen_harness_pack.py`, method docs, UI manifest). CI regenerates and diffs; a stale artifact fails the PR.
3. **One envelope per operation family.** Surfaces may add only keys in the parity test's explicit `ALLOWED_EXTRA` map; undeclared keys on one surface fail CI.
4. **Errors go through the taxonomy.** Typed errors from `corpus_kb/errors.py`; one failure class = one HTTP status + socket code + CLI exit code. No catch-all `except Exception → 400` handlers.
5. **Layering is law.** Import direction `api → tools → handlers → kernels → storage`, enforced by import-linter (the derived-index/kernel plane, latency pass Wave RA: arena read/write kernels live between handlers and storage; a kernel imports numpy/Arrow for math, takes its storage connection injected, and never imports upward). No pipeline logic in surface modules.
6. **Plain English (ASD-STE100) everywhere user-facing.** Short active sentences ≤ 20 words, simple words, no idioms — error messages, help text, doctor output, docstrings, docs. Vale lints the docs. `pytest -m ste` lints docs (grade ≤ 12 until the Wave-5B rewrite) plus the session-chat/UI strings (grade ≤ 9). The error-remediation walk and the tool docstring walk retired in perf-program W0-b (owner ruling 2026-11-27). The plain-English rules stay binding as authoring guidance.
7. **Size and hygiene gates.** Source files ≤ 250-line soft limit; xenon complexity gates, vulture dead-code, deptry unused deps. Wave 4 adds four gates. `poe dup-check` is the duplication ceiling (jscpd over src/, threshold 1.6; ratchet down after merges). `poe audit-deps` audits dependencies with `uv audit --locked`. Audit findings that no lockfile edit can fix get a written reason each in `uv.toml [audit]`. `poe size-ratchet` caps function-statement and file-length counts. It also holds a per-file `max_file_lines` ceiling for each file already over the limit. Such a file cannot grow. `poe cover-floor` guards the coverage floor. `poe warning-ratchet` holds the live suite at the `pytest_warnings` ceiling (#294; measurement env pinned to `.[dev,duckdb,inductive,postgres]` + Ollama UP). Baselines live in `scripts/quality-baselines.json`. Numbers only move the honest way: ceilings down when code shrinks, floor up when tests land.
8. **Run the gates through poe.** `poe lint`, `poe types`, `poe verify`, `poe gen`. CI runs the same targets — local bypasses get caught. Wave 4 adds `poe validation-gate` (ingest validators + mode semantics + determinism; ci.yml / validation-gate).
9. **Deterministic output.** Query/search results stably ordered with tiebreakers; harnesses must be able to snapshot them.
10. **Every new gate needs three things:** a `poe` target, a CI job calling it, and a map row (+ a line here). A local-only gate is not a gate. Landed under this rule: `plugin-manifest` (issue 331 M3; `poe plugin-manifest`, ci.yml / plugin-manifest; manifest structure + version lockstep). It also covers `plugin-tests` (issue 331 rebuild; `poe plugin-tests`, ci.yml / plugin-tests; stdlib suite under `plugins/corpus-rag/tests/`). It covers `persona-meter` (issue 441; `poe persona-meter`, ci.yml / persona-meter; offline novice walk + committed baseline).
It covers `default-features` (W1-d; `poe default-features`, ci.yml / default-features; no feature silently dead at default). `tests/test_default_features_honesty.py` walks every enabled flag in both default files. The test fails any `enabled: true` row with `backend: null`. It covers `docker-smoke` (`poe docker-smoke`, ci.yml / docker; app-image build + degraded ingest/search smoke; skips honestly where no docker CLI exists, enforced on ubuntu). It covers `toolname-lockstep` (issue 416; `poe toolname-lockstep`, ci.yml / toolname-lockstep; the `autoApprove` allowlist derives from the catalogue + `surface_registry`, exact set equality pinned both directions). It covers `pypi-smoke` (`poe pypi-smoke`, weekly-reports.yml / pypi-smoke; weekly report-only cron since the CI value cut, owner ruling 2026-12-06). The job installs the published wheel in a fresh venv and proves the CLI boots. It skips honestly where PyPI is unreachable. It covers `bench-latency` (`poe bench-latency`; weekly-reports.yml / bench-latency, weekly report-only since the CI value cut). Owner ruling 2026-12-06. The P1-P4 p50 ceilings in quality-baselines.json govern the weekly report and the local check. It covers `bench-ops` (W0; `poe bench-ops`, weekly-reports.yml / bench-ops; weekly report-only on the ubuntu reference leg). The CI value cut (owner ruling 2026-12-06) retired the windows and macOS legs. The seven per-op probes print one JSON line artifact. `bench_ops_*` ubuntu-reference ceilings govern the weekly report and the local check (enforcing locally since W0-b). It covers `config-backend-parity` (`poe config-backend-parity`, ci.yml / config-backend-parity; every config leaf declared with backends, behavior, reader). Undeclared keys fail both directions. Readers must contain the key. Refusal rows bind to the `backend_gates` tests. It covers `arena-probe` (latency pass Wave RA + Wave 1; `poe arena-probe`, ci.yml / arena-probe). The structure half (binding-drift contract, derivation determinism, arena envelope row shape) enforces on every run; the timing half (top-10 BLAS read p50 under `bench_arena_read_p50_ms`, recall parity SQL-vs-arena on real stored vectors) runs on the reference machine only and skips with a SKIP line where no corpus database exists. It covers `kernel-bindings` (latency pass Wave RA; `poe kernel-bindings`, ci.yml / kernel-bindings). A stdlib fixture matrix proves a stale or missing `machine.json` re-derives to the default binding and never fails. It covers `footprint` (moving-parts design F0; `poe footprint`, weekly-reports.yml / footprint; weekly report-only on the ubuntu reference leg). The CI value cut (owner ruling 2026-12-06) moved it off the PR path. Three fresh-venv legs run the BARE, PRESENT, and IDLE probes with the built wheel. The weekly table reports per-row verdicts and exits 0. Local `poe footprint` still checks counts exactly. Bytes and seconds sit under wide `_max` ceilings in the `footprint` baselines block. Ceilings only ratchet down. The windows leg is retired; macOS is excluded. It covers `capability-gate` (moving-parts F1; `poe capability-gate`, ci.yml / capability-gate). The gate reads the AST, not text. It counts the 12 section-5 provision patterns outside `src/corpus_kb/capabilities/`. The baseline is 19 and moves down only. It covers `boot-latency` (latency pass Wave 0c; `poe boot-latency`, ci.yml / boot-latency; path-gated by `boot_latency_code`). The stdlib-AST lazy-import structure rule (no module-level `unstructured`/`spacy` in `src/corpus_kb`) enforces on every run; the degraded boot p50 checks against `bench_degraded_boot_p50_ms`, pinned from the Wave 0c probe row, moving only down. The CI job runs the same script with `--timing-advisory` (runner hardware is not the recorded reference machine); honest skips print a SKIP line. The <1 s program target rides Wave 3's cold-import gate. It covers `manifest-import` (latency pass Wave 3; `poe manifest-import`, ci.yml / manifest-import). The stdlib-AST lean-plane structure rule (`src/corpus_kb/manifest` imports only stdlib + `corpus_kb.contracts*` + sibling manifest modules at module level) enforces on every run; the manifest cold-import p50 checks against `bench_manifest_surface_import_p50_ms` (seat 100 ms, quiet-band slowest sample x 1.19; the 300 ms program ceiling bounds it; moves only down). The CI job runs the same script with `--timing-advisory` (the boot-latency honesty pattern). The manifest plane derives the search family's surface adapters from the catalogue rows; one row drives CLI, HTTP, socket, and (with `mcp_tools`) MCP.ingest-writes` (latency pass Wave 2b; `poe ingest-writes`, ci.yml / ingest-writes; path-gated by `ingest_writes_code`). One timed 8-chunk write unit on the measured trace shape (96 statement rows, 58 shadow_chunks, 56 shadow_vectors) through the real engine seams; the statement-time p50 holds `bench_ingest_writes_p50_ms` (300 ms at landing against the 2.98 s pre-Arrow measurement; moves only down). The CI job runs the same script with `--timing-advisory`.
>>>>>>> origin/feature/engine-latency-2b
11. **UI SPA gates (D17).** `ui-lint`, `ui-test`, `ui-build` (includes the bundle budget), `ui-licenses`, `ui-manifest` (wired into `poe gen`), `ui-e2e` (Playwright smoke + axe on a live throwaway server). Each needs a `poe` target, a CI job, and a map row per rule 10.
12. **Config-backend parity gate (duckdb-parity program PR-9).** Every config leaf in `get_default_config()` and the packaged `config.yaml` carries one declaration row in `config_backend_matrix`. Per-op backend rows live in `ops_backend_matrix`. `poe config-backend-parity` enforces the set equality in BOTH directions. It greps each declared reader for its key (the folded-in dead-key check). One gate — never a separate dead-key gate. Refusal rows must bind to `tests/test_backend_gates.py`. The same inventory powers the unknown-key WARN in `validate_configs` and `corpus-kb doctor`. The WARN never errors; the exit code stays 0. Legacy `search.*`-style aliases stay accepted.

## Known Issues (check open GitHub issues before fixing)

No standing entries. The former list is closed on GitHub: #17 (zero-data-loss shutdown/restart), #31 (transformer NER), #2 (PyPI publish). Check the tracker (`gh issue list`) for current open issues before you plan or fix.

## Repository Map

No `codemap.md` — orient via the structure section above + `docs/DEVELOPMENT.md`.

Default embedding model `qwen3-embedding:4b` (2560d — the fixed `halfvec(2560)` schema width). `nomic-embed-text` (768d) cannot insert into the shipped schema, and `qwen3-embedding:8b-q8_0` (4096d) needs a schema migration first; the model↔schema matrix is in `docs/ADMIN.md`. PostgresML (`pgml`) can serve smaller embedders in-database, but not this one.
