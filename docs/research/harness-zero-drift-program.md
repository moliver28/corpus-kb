# Harness Zero-Drift Program (October 2026)

Status: COMPLETE. All five waves shipped to master with green CI:
W1 `af00703` (#93), W2 `1348c2c` (#95), W3 `3f34819` (#96),
W4 `4c91db7` (#98), W5 `c690121` (#99). The standards below stay binding;
the CI enforcement map is live. The sentence-length ratchet is closed
(163 violations rewritten to 0; the Vale rule is now level: error).
Known ratchets: xenon D → C,
`uv.lock` regeneration (standalone dependency PR).
Perf program: W0 landed — W0-a `acffdf74` (#647, per-op bench harness, report-only) and W0-b `b41cee57` (#649, ceilings + gate amendments, enforcing).

## Purpose

A harness — human or AI agent — must get the same answer
for the same operation on every surface. Today it does not. This program closes
every gap. Then it makes future gaps impossible to miss.

"Zero drift" means, for every operation:

1. Same parameters, same defaults, on CLI, MCP, HTTP, and socket.
2. Same result envelope shape on every surface.
3. Same error meaning: one failure maps to one HTTP status, one socket code,
   one CLI exit code, everywhere.
4. Help text, docstrings, and docs say what the code does. No stale claims.
5. Output is plain English (ASD-STE100): short active sentences, simple words.

## Audit findings (2026-10-14, four parallel surveys)

Confirmed defects, worst first. Evidence is `file:line` on master `2632368`.

| # | Defect | Wave |
|---|--------|------|
| 1 | MCP stdio is declared everywhere but does not exist. `--transport stdio` exits 2 (`cli.py:44`). `mcp[cli]` is a required dependency that no code imports. Default config transport is `stdio`. 16 of 33 "valid tool names" have no function. | 4 |
| 2 | GET `/api/release/status` calls `release_status` without `pg_pool` → TypeError → 400 on every call (`research_http.py:273`, `release_tools.py:120`). No test calls routes. | 1 |
| 3 | `list_documents` tool returns a hardcoded empty success (`ingest_tools.py:130`). HTTP and socket return real data. | 1 |
| 4 | Ingest-file runs two pipelines: CLI/tool (binary-safe, strategy-aware) vs HTTP/socket `command_handler` (UTF-8 text only, no pptx, different `source_type` meaning, extra envelope keys). | 1 |
| 5 | Socket drops params HTTP accepts: `search.source_type`, `add_relation.weight/metadata`. Unknown method maps to -32603, docstring promises -32601. | 1 |
| 6 | Projection catch-up runs on CLI only. HTTP/MCP callers get late projections. | 1 |
| 7 | HTTP error envelope: one catch-all 400 for everything, copied 28 times. `verify` alone uses 500 + `message`. `ingest-reembed` unavailable → 200; `ingest-status` unavailable → 503. | 2 |
| 8 | No cross-surface envelope comparison anywhere. Parity tests check existence only, never params, defaults, or envelope keys. | 2 |
| 9 | Query ordering is unstable: score-only ORDER BY, no tiebreaker. Identical queries can permute tied rows. | 2 |
| 10 | Oversized files: `cli.py` 1250, `ingest_common.py` 1050, `install.py` 1011, `query_handler.py` 941 (one 435-line method), `http.py` 867 (28× duplicated error envelope). Wired-pool bootstrap duplicated 4×. Default-tenant literal defined 6×. | 3 |
| 11 | Config rot: 11 dead keys. `CORPUS_KB_STORAGE_PATH` crashes config load (KeyError). 13 env vars undocumented. `docs/ADMIN.md` states wrong defaults. | 4 |
| 12 | No `src/corpus_kb/__init__.py`; no `__version__`; packaging uses classic find which needs it. PyPI (issue #2) blocked on structure. | 4 |
| 13 | Dimension-switch hazard: write path never pads or slices; schema comment claims a "max-capacity slot" that pgvector typmod does not honor. Default 768-dim model against `vector(4096)` column is unverified. | 4 |
| 14 | Doctor has no `--json` and always exits 0. Research cycle cannot run headless (interactive-only approval). Exit codes documented nowhere in help. | 5 |
| 15 | Docs: `harness-distribution.md` claims MCP-stdio ships. README/INSTALL say port 5432; compose publishes 5433. Hidden knowledge (default tenant, RLS GUC, ports, source_type vocabularies) appears in no doc. | 5 |

## Program standards

- **ASD-STE100** for all user-facing strings: error messages, help, doctor
  output, docstrings, docs. Short active sentences (20 words or fewer).
  Simple everyday words. No idioms. One instruction per sentence.
- **Ninth-grade rule**: a 9th-grade student can read the README quickstart
  and the output of every command. They can know what happened and what to
  do next.
- **Registry-first**: the surface registry stays the source of truth for
  research/coding/release surfaces. The deep-parity catalogue (Wave 2) becomes
  the source of truth for cross-surface envelopes. Generators, not copies:
  `scripts/gen_harness_pack.py --check` stays green in CI.
- **Behavior-preserving splits** in Wave 3: pure moves. SQL moves byte-identical.
  Tests may change only where they pinned a defect.
- **One dynamic-DDL seam (sanctioned 2026-11-06, owner ruling)**: each
  research project gets its own physical raw table (`raw_<slug>`). This is
  the ONLY allowed runtime DDL outside migrations. Rules for the seam:
  `storage/project_tables.py` is the single factory; identifiers pass
  through `storage/sql_ident.py` only; every runtime table gets one row in
  the static `project_tables` registry migration table, so schema-parity,
  doctor, backup, and migrate-data enumerate them. The registry migration
  itself is static DDL; the raw tables are runtime DDL created by the
  factory. No other module may run dynamic DDL.
- **Release version lockstep (owner ruling 2026-11-27, issue #568)**: the UI
  version in `ui_src/package.json` bumps in the same commit as the
  `pyproject.toml` version on every release. This is a rule, not a gate —
  no `poe` target, CI job, or map row.

## UI SPA program amendments (D17, 2026-10-25)

The UI SPA program amends four rules of this document. The program
plan lives at `docs/research/ui-spa-program-plan.md`. The amendments
land in this document first, before any implementation.

1. **Code budget rule, program-scoped.** The "1% net-new code" target
   is suspended for this program. A hard budget replaces it: 8,000
   net-new lines or fewer (Python + TypeScript + strings; tests
   excluded). The per-area table in spec §16 of
   `docs/research/ui-spa-desk-research.md` (minus all agent rows) is
   the working estimate. Each PR reports its cumulative burn against
   the §16 areas. The SPA must not contain business logic; that rule
   is added alongside the budget. Overrun rule: 50% consumed before
   Task 6 opens → stop and re-scope with the owner. The same applies
   at 70% before Task 7 opens. Cut screens, never tests or gates.
   Test and fixture LOC appear in each PR report. They are visible,
   but ungated. Honesty clause: net LOC grows ~7×. A 1,046-line
   NiceGUI surface is replaced by a budgeted SPA. The end-state
   scorecard in the Definition of done carries the maintainability
   claim, not the line count.
2. **Hygiene rules extend to TypeScript.** The 250-line file limit
   and the ASD-STE100 plain English rule now apply to both languages.
   The ban on `any` and `@ts-ignore` mirrors the Python
   `type: ignore` ban. A new `pytest -m ste` file checks
   `ui_src/src/strings/en.json`.
3. **Five new gate rows.** Each gate gets a `poe` target, a CI job, a
   map row, and an `AGENTS.md` line per rule 10. The rows below follow
   the CI enforcement map format. `ui-build` includes the bundle
   budget. `ui-manifest` is wired into `poe gen`.
4. **Renovate.** The npm manager is enabled for `ui_src/`. Updates
   are grouped as `ui-deps` and run monthly. The solo owner keeps
   the churn low. Security updates run immediately.

| Gate | CI enforcement | Workflow / job | Lands |
|------|----------------|----------------|-------|
| UI lint | `poe ui-lint` | ci.yml / ui | UI SPA Task 3 (PR-1) |
| UI test | `poe ui-test` | ci.yml / ui | UI SPA Task 3 (PR-1) |
| UI build | `poe ui-build` (includes the bundle check); `poe ui-bundle` calls it directly | ci.yml / ui | UI SPA Task 3 (PR-1); budget gate Task 6a (PR-5a) |
| UI licenses | `poe ui-licenses`: production allowlist (MIT, Apache-2.0, BSD, ISC, 0BSD) writing the committed `ui_licenses.lock.json` (production tree only; dev trees are platform-specific) | ci.yml / ui | UI SPA Task 4 (PR-2) |
| UI manifest | `poe ui-manifest` (drift check); also runs in `poe gen` | ci.yml / ui | UI SPA Task 4 (PR-2) |
| UI e2e + a11y | `poe ui-e2e`: Playwright smoke + axe scan on a REAL throwaway server (scripts/ui_e2e.py boots corpus-kb, preloads the demo corpus); REQUIRED job — it degrades without Ollama exactly like the pytest suite. Skip rule (honest, F5 ruling 2026-11-13; CI value cut 2026-12-06): the job needs `changes` and `ui` — the `test-ubuntu` wait was removed by owner ruling 2026-12-06, so the smoke stops queuing behind the long ubuntu leg — so an upstream `ui` failure SKIPS it, and GitHub counts a skipped job as passing branch protection. A skipped run is INVALID, not a pass — it proves nothing about the smoke. A green run never certifies the ask path either: this job's LLM endpoint is a closed port by design, so the ask always renders the degraded evidence list. A failed model pull does fail the job (the pull step has no continue-on-error). Ollama models are cached under the job's own key | ci.yml / ui-e2e | UI SPA Task 9 (PR-6); skip rule F5 (2026-11-13) |

## The zero-drift gate

`tests/test_surface_parity_deep.py` (Wave 1 seed, Wave 2 full):

- A catalogue lists every cross-surface operation with its arguments.
- The test calls the tool function, the HTTP route, and the socket method.
  The arguments are identical, with a stubbed database (no live Postgres in
  CI).
- It asserts equal envelope key-sets, minus an explicit `ALLOWED_EXTRA` map.
  An undeclared extra key on any single surface fails the test, with a diff.
- Wave 2 adds CLI `--json` to the comparison and grows the catalogue to all
  registered operations.

## How to add an operation after this program

1. Add the row to the deep-parity catalogue (or surface registry, for
   research/coding/release surfaces).
2. Implement the shared handler in `tools/` (this is the MCP surface).
3. Wire the thin CLI, HTTP, and socket adapters to call the same handler.
4. Run the generators (`gen_harness_pack.py`) and the parity tests.
5. CI refuses the PR if any surface drifts.

## Waves

### Wave 1 — Stop the lies (correctness)

Packages run in parallel worktrees; integrated onto `feature/zero-drift-w1`.

- **A route-truth**: fix `release/status` + its whole defect class; add
  `tests/test_http_route_smoke.py` so every declared route is called in CI.
- **B honesty**: real `list_documents`; honest `delete_document` (tenant
  honored, true cascade docstring, actionable error). The socket passes
  `source_type`/`weight`/`metadata`; unknown method → -32601. All 9 socket
  methods are covered by awaits tests.
- **C one-ingest**: HTTP/socket ingest-file goes through
  `tools.ingest_tools.ingest_file`; `aggregate_id`/`aggregate_version` become
  declared additive keys. One `source_type` meaning; a unified
  `ingest_text` whitelist; catch-up symmetry in shared tool functions.
  parity seed test.

Done-when: full suite green, ruff clean, route smoke + parity seed in CI.

### Wave 2 — Contract layer

- Error taxonomy (`corpus_kb/errors.py`): typed errors; one mapping to
  HTTP status, socket code, CLI exit. All HTTP routes through one helper;
  the 28 copies die. `verify` and `ingest-reembed` status bugs fixed.
- Envelope helpers for search/list/graph/tags/sql/stats; the two ingest
  envelope families get names (`ingest.envelope.v1`, `research.envelope.v1`)
  and documented fields.
- Deep parity harness at full catalogue; CLI `--json` joins the comparison.
- `corpus-kb operations`: machine-readable inventory of every operation —
  surfaces, params, defaults, envelope keys, exit codes. Generated from the
  catalogue.
- Query determinism: stable tiebreakers on all score ORDER BYs.

### Wave 3 — Splits and dedupe (behavior-preserving)

- `cli.py` → `cli_support` + `cli_research` + `cli_coding`; `wired_pool`
  context manager replaces 4 copies of the bootstrap.
- `query_handler.py` → vector arms + CRUD modules; `tenant_connection`
  adopted; SQL moves byte-identical.
- `http.py` → route modules + single error helper; default-tenant constant
  unified to one definition.
- `ingest_common.py` → embed/extract/reembed modules; `install.py` →
  state/profiles/steps; `release_handlers`, `doctor_research`, `retrieval`,
  `registry/surfaces` (the surface register) gets its natural seam.
- Dead code removed: `handlers/error_handling.py` (deleted: its only caller
  was one test), `reset_query_handler`, `_get_tenant_id`, `tenant_id_of`.

### Wave 4 — Interop and the real MCP server

- FastMCP stdio server: `--transport stdio` serves the registered tools.
  The `mcp` dependency becomes real. Editor configs (`mcp-configs/*`) work
  as shipped. `harness-distribution.md` becomes true.
- PyPI (issue #2): `__init__.py` + `__version__`; wheel + sdist build;
  clean-venv install test; `corpus-kb --version`.
- Config truth: dead keys removed or aliased; `CORPUS_KB_STORAGE_PATH`
  fixed; one env-var table; `graph.extractor` gains an `extraction.backend`
  alias; graph fallback logged, never silent.
- Dimension safety: verify the 768-vs-`vector(4096)` insert behavior on a
  live database. Add validation with an honest error naming the fix.
  Document the model↔schema matrix.

### Wave 5 — Plain language and harness ergonomics

- ASD-STE100 pass on errors, help, doctor `fix:` lines, docstrings.
- README quickstart rewrite (ninth-grade level); port 5432/5433 fixed;
  new `docs/OPERATIONS.md`: exit codes, ports, vocabularies, tenant/RLS
  contract, the full hidden-knowledge list, documented.
- `research cycle --approve` for headless runs; exit codes in `--help`.
- Regenerate harness pack; `gen_harness_pack.py --check` green.

## OSS tooling adoption

Chosen to enforce the standards above without duplicating existing gates
(ruff, pyright, syrupy, commitizen, CodeQL, mimosa are already in place).

| Tool | Enforces | Wave |
|------|----------|------|
| FastMCP in-memory `Client` | MCP surface joins the parity harness, tested in-process (no stdio subprocess) | 2→4 |
| OpenAPI 3.1 export from the catalogue (`corpus-kb operations --openapi`) | machine-readable API truth; input for schemathesis/oasdiff | 2 |
| schemathesis | property-based conformance fuzzing of HTTP routes against the spec | 2 |
| oasdiff | PR-time breaking-change diff of the spec | 2 |
| import-linter | layering contracts (api→tools→handlers→storage); kills shadow pipelines | 2 |
| poethepoet | `poe gen` / `poe verify` — the update workflow as commands, in pyproject | 2 |
| vulture | dead-code detection with a whitelist file | 3 |
| deptry | unused/missing dependencies (would have flagged the unused `mcp` dep) | 3 |
| xenon (or ruff C901) | per-function complexity gate | 3 |
| diff-cover | coverage gate on changed lines only | 3 |
| pre-commit | run the CI gates locally before push | 3 |
| Vale (+ official GitHub Action) | prose linting; custom "Corpus STE" style: ≤20-word sentences, STE100 banned words | 5 |
| textstat | Flesch-Kincaid grade ≤ 9 gate on docs; repo-native pytest enforces the same on docstrings/error strings (Vale cannot reach Python strings) | 5 |
| asd-ste100-skill (MIT, agent-side) | optional rewriter aid during the Wave 5 STE pass; not a CI gate | 5 |

Note: no mature standalone OSS ASD-STE100 checker exists (BSEC, HyperSTE,
Congree are commercial). Issue 9 of the spec is free to download from
asd-ste100.org. It is the rule source for our Vale style and native checker.

## CI enforcement map

Each rule lands in CI together with the tooling that implements it. A wave's
PR is not done until its job is green on GitHub Actions. CI calls the same
`poe` targets developers run locally (one source of gate commands).

| Rule | CI enforcement | Workflow / job | Lands |
|------|----------------|----------------|-------|
| Route liveness | `tests/test_http_route_smoke.py` runs in the test job; a dead route fails the PR | ci.yml / test | 1 |
| Cross-surface envelope parity | `tests/test_surface_parity_deep.py` in the test job; undeclared key on one surface fails with a diff | ci.yml / test | 1 (seed) → 2 (full) |
| MCP surface parity | FastMCP in-memory `Client` calls in the same parity test | ci.yml / test | 4 |
| OpenAPI spec freshness | NOT WIRED — planned in Wave 2, no job ever landed. Verified against `.github/workflows/` on 2026-10-30 (PR-F): no `contract` workflow exists | none | — |
| Breaking API changes | NOT WIRED — `oasdiff` never landed; same verification as above | none | — |
| HTTP conformance | NOT WIRED — `schemathesis` never landed; same verification as above | none | — |
| Layering | `poe lint-imports` (`lint-imports`, contracts in `pyproject.toml`). TRUTHFUL AS OF 2026-10-20 (sp-suite-hardening): before that date this row was aspirational — no poe target and no CI step ran the contracts. Wave F added both and fixed the two violations the first run exposed (lazy `tools → server_wiring → api` chains in `tools/graph_read_tools.py` and `tools/query_tools.py`, now importing `storage.graph_factory` directly) | ci.yml / lint | F (wired; first declared Wave 2) |
| Gate commands | all CI jobs call `poe lint`, `poe types`, `poe verify`, `poe gen` — not raw commands | ci.yml (all jobs) | 2 |
| Dead code | `vulture src/` with `tests/whitelist.py`; new hits fail | ci.yml / lint | 3 |
| Unused / missing deps | `deptry src/` | ci.yml / lint | 3 |
| Function complexity | `xenon src/ scripts/ --max-absolute C --max-average B` (the absolute gate is C; W6B split the D blocks in src/, and chore/gates-scripts-hygiene widened the scan to scripts/ and decomposed its four D/E blocks). PERF-PROGRAM APPEND (owner ruling 2026-11-27): xenon stays C absolute / B average; a perf rewrite may introduce a named D-block ONLY after this row is amended first with the function name and the decomposition wave (program-doc-first rule) | ci.yml / lint | 3; perf-program append W0-b |
| Coverage on changes | `poe cover-diff` (`diff-cover coverage.xml --fail-under 90`) after the ubuntu suite run. The compare anchor is the change's own base branch (CI env `DIFF_COMPARE`; local runs default origin/master). A develop-to-master sync PR (head chore/sync-*) grades against origin/develop: the sync adds no code and its only delta there is the CHANGELOG splice — grading it against master would re-grade the carried cycle. TRUTHFUL AS OF 2026-10-30 (PR-F); compare-anchor amendment 2026-12-15 | ci.yml / test-ubuntu | 3 (target) → PR-F (wired); base-anchor amendment 2026-12-15 |
| Generated artifacts | `poe gen` (harness pack, method docs, UI manifest — all three generators run `--check` and exit 1 on drift), then `git diff --exit-code`. The old `cog --check docs/*.md` row was stale: cog never shipped and was verified absent on 2026-10-30 | ci.yml / gen-drift | 2 (pack) → PR-F (job) |
| ASD-STE100 prose | Vale GitHub Action with `.vale.ini` + `styles/CorpusSTE`; `SentenceLength` is `level: error` (ratchet closed 2026-10-13: 163 warnings rewritten to 0) and blocks the PR | docs-quality.yml | 5 (error: w6a ratchet) |
| Grade level + string rules | `pytest -m ste` walks docs and session-chat/UI strings only (perf program owner ruling 2026-11-27): the error-remediation walk and the MCP tool docstring walk retire from the gate; rule 6 plain-English stays binding as authoring guidance for the strings those walks used to cover. `poe ste` help text updated accordingly (Flesch-Kincaid ≤ 9, sentence ≤ 20 words) | ci.yml / test | 5; scope narrowed perf-program W0-b |
| Config truth | `validate_configs.py` extended: dead-key and env-var-table checks fail the build | ci.yml / validate-configs | 4 |
| Schema parity (DuckDB port) | `poe schema-parity` (`scripts/schema_parity_gate.py`, sqlglot 30.x static-only) folds `storage/schema.sql` + forward `migrations/` and `migrations_duckdb/` into final CREATE TABLE/SEQUENCE/INDEX states and diffs columns, PKs, uniques, FKs, sequences, and plain indexes. Undeclared drift fails the PR, and a STALE allowlist row (declared but no longer real) fails too. It does NOT cover dynamic EXECUTE-format DDL (declared in the gate allowlist), RLS/policies (PG-only by design), or runtime index managers (FTS/vss) | ci.yml / lint | G (issue #127) |
| Profile truth | `poe validate-profiles` (`src/corpus_kb/_setup/validate_profiles.py`): every `profiles/*.yaml` must parse against the loader schema, name only live ingestion strategies, reference only catalogue claim-template ids, and point `seeds_file` at an existing file. A profile that references a missing seam fails the PR (Living Corpus W5) | ci.yml / type-check step | W5 |
| UI lint and types | `poe ui-lint`: ESLint plus `tsc --noEmit` over `ui_src/`. TypeScript strict; `any` and `@ts-ignore` are hard errors (the mirror of the Python `type: ignore` ban) | ci.yml / ui | UI SPA Task 3 |
| UI unit tests | `poe ui-test`: vitest over `ui_src/` (jsdom; antd stubs in `src/test/setup.ts`) | ci.yml / ui | UI SPA Task 3 |
| UI build | `poe ui-build`: Vite 8 build into `src/corpus_kb/ui_dist/` (base `/app/`). The gzip budget cap is 350 kB per initial route, set from the Task 3 probe data (shell 191.7 kB + probe screen 131.4 kB = 323 kB). `ui_src/scripts/check-bundle.mjs` enforces the cap inside this target and as `poe ui-bundle` (landed Task 6a, PR-5a) | ci.yml / ui | UI SPA Task 3; gate Task 6a |
| Ingest validation gate | `poe validation-gate`: the Wave 4 ingest validators (offset invariant, coverage, budget), the off/advisory/enforce/calibrate mode semantics, the off-mode byte-identity pin, and the semchunk/dedup lazy seams (`tests/pipeline/`, `tests/ingestion/`). Extras stay uninstalled, so the extras-less contract is under test | ci.yml / validation-gate | unified-ingestion Wave 4 |
| UI licenses | `poe ui-licenses`: `scripts/ui_licenses.py` runs `pnpm licenses list --prod --json`, enforces the allowlist (MIT, Apache-2.0, BSD, ISC, 0BSD, plus CC0-1.0/MIT-0), and writes the committed `ui_licenses.lock.json`; the lock records the production tree only (dev trees carry OS-specific native packages) | ci.yml / ui | UI SPA Task 4 |
| UI manifest | `poe ui-manifest`: `src/corpus_kb/_setup/gen_ui_manifest.py` merges `registry.surfaces.SURFACES` with `research_http.tool_routes()`, diffs `src/corpus_kb/ui_manifest.json` plus `ui_src/src/api/ops.generated.ts` and `thresholds.generated.ts`, and exits 1 on drift. Also wired into `poe gen` | ci.yml / ui | UI SPA Task 4 |
| Duplication (python) | `poe dup-check`: jscpd (pinned in `ui_src/package.json`) over `src/`, Python-only surface (`.jscpd.json` ignores ui_dist, `__pycache__`, `*.sql`, `*.yaml`, `*.json`), `--threshold 1.59` vs the 1.54 measured on chore/store-writer-dedup after the store-writer dedup (#233) (125 clones, 567 files). Ratchet the threshold down in the PR that removes a clone family. PERF-PROGRAM APPEND (owner ruling 2026-11-27): the threshold may rise above 1.59 ONLY in a PR whose body names the new clone family and the wave that extracts it; the extraction PR must bring it back to <= 1.59 | ci.yml / dup-check | PR-F, ratcheted in the follow-up chore; perf-program append W0-b |
| Dependency CVEs | `poe audit-deps`: `uv audit --locked` audits the committed `uv.lock` (direct + transitive, all groups) against OSV and fails on a stale lock. Unfixable findings are ignored in `uv.toml [audit]` with a written justification per entry. PR-time job here plus a weekly sweep. Policy (F4 ruling, 2026-11-13): a red audit-deps requires a fix PR or a `uv.toml` written-reason row; a bare red master is a program violation | ci.yml / audit-deps + dependency-audit.yml (weekly cron) | PR-F |
| Size ratchet | `poe size-ratchet` (`scripts/size_ratchet.py`, stdlib): counts ruff `PLR0915` findings over `src/` + `scripts/` + `tests/` and files over the 250-line soft limit under `src/` + `scripts/`, comparing both with `scripts/quality-baselines.json`. Above baseline fails; at or below passes (report-only ratchet — lower the numbers in the PR that shrinks the code, never raise them; scripts/ joined the file scan with its five over-limit files split in chore/gates-scripts-hygiene, so the baselines did not move; since chore/ratchet-ci-hygiene (momus F11) the gate also enforces the per-file `max_file_lines` ceiling map in the same JSON — every file over the soft limit is capped at its recorded size, and growth, a removed entry, a shrunk-under entry, or an uncapped over-limit file all fail the gate; since issue #543 the ceiling map also covers `plugins/corpus-rag/` (every file over the limit is capped) and the named `tests/` wave-test cluster — under those two trees a ceiling is enforced when recorded but never demanded, so the wide over-limit tests cluster is not forced to file 160 ceilings in one PR). PERF-PROGRAM APPEND (owner ruling 2026-11-27): a perf-program PR may raise a per-file `max_file_lines` ceiling ONLY when the file cannot be split without behavior risk (SQL string blocks, bench harness), with the raise + justification in that PR body and the ceiling lowered again in the split PR; the default stays "never raise; split instead" | ci.yml / lint | PR-F; perf-program append W0-b |
| Coverage floor | `poe cover-floor` (`scripts/coverage_floor.py`, stdlib): overall line rate from `coverage.xml` must stay at or above `coverage_floor` in `scripts/quality-baselines.json` (set 0.5 points under the measured value at adoption). Runs after the same ubuntu suite run that feeds `cover-diff`. Both coverage gates run only when the Ollama path gate is open: a gate-closed suite run deselects the `ollama`-marked modules, so its rate is not comparable with the floor; the gates short-circuit green behind a notice step instead of re-baselining (owner decision 2026-11-22) | ci.yml / test-ubuntu | PR-F; gate-closed skip 2026-11-22 |
| Pytest warnings ratchet | `poe warning-ratchet` (`scripts/warning_ratchet.py`): the live suite's warning count, taken through pytest's own `pytest_warning_recorded` hook (pytest 9 dropped the junit warnings attribute), must stay at or below `pytest_warnings` in `scripts/quality-baselines.json` (ceiling 0, measured in the pinned environment: `.[dev,duckdb,inductive,postgres]` + Ollama UP, re-measured 2026-11-04). Above the ceiling fails the PR. The warning-ratchet job runs on every PR. When the path gate is closed it short-circuits green BEFORE any Ollama install (visible notice step). When open it runs the full models-up suite against the `pytest_warnings` ceiling in the pinned extras env (dev+duckdb+inductive+postgres), with the same Postgres service the ubuntu test leg uses and Ollama served best-effort, so the measured population matches the suite, not a skip-heavy subset. Warning enforcement on non-rag PRs is explicitly relaxed by owner decision 2026-11-22 | ci.yml / warning-ratchet | W11 (#294); relaxed 2026-11-22 |
| Persona meter | `poe persona-meter` (`scripts/persona_meter.py` + `scripts/persona_ratchet.py`): the deterministic offline novice walk visits every register method in the doctor-journey build order and routes it in pinned phrase mode (no Ollama, no database, no network), recording phrase-resolution steps, failed attempts, and wall time at the novice-default recipe. Phrase-resolution steps measure how many attempts a row's own seeded phrases need to resolve — phrase specificity, not novice difficulty (owner-confirm F7) — and #440 consumes them only through human review. Ceilings live in the committed baseline `tests/fixtures/persona_meter/report.v1.json` (schema `schema.v1.json` declares which fields gate); only phrase-resolution steps gates, wall time is report-only, and rung grades stay human-applied labels | ci.yml / persona-meter | 441 |
| Marketplace manifest | `poe plugin-manifest` (`scripts/plugin_manifest_gate.py`, stdlib): `.claude-plugin/marketplace.json` structure per the marketplace reference (name rules, reserved names, `./` source paths, descriptions, semver) plus version lockstep with `plugins/corpus-rag/.claude-plugin/plugin.json` once the plugin tree lands (issue 331 step 1); before the import the gate prints one note line and passes. This repo is the plugin marketplace (owner directive 2026-11-05, issue 331 M1–M4) | ci.yml / plugin-manifest | 331 |
| Plugin suite | `poe plugin-tests` (stdlib pytest under `plugins/corpus-rag/tests/` — hook fire/no-fire matrix, marks rate limit, engine-path resolution, manifest lockstep; the plugin's own `pytest.ini` isolates it from the engine config). The plugin is built fresh in-tree (owner directive 2026-11-06, issue 331) | ci.yml / plugin-tests | 331 |
| Docker compose smoke | `poe docker-smoke` (`scripts/docker_smoke.py`, stdlib): builds the app image from the repo-root context (the Dockerfile's wheel self-check fails the build when `ui_dist/index.html` or the packaged config.yaml is missing from the wheel), asserts the default-stack contract (`compose config --services` with no profile must list exactly `postgres`), boots the `app` profile stack through the healthchecks, polls the host-mapped `/app/` route (the LAN path a NAS user takes), runs `corpus-kb doctor` inside the container (exit 0), and does one degraded-mode `ingest-text`/`search --json` round trip that asserts the marker text returns (zero-vector mode is the expected shape: no Ollama, CI never pulls models — the ingest envelope may honestly read `partial` with an exit 1 there, and the gate passes only when the chunks stored and the degraded flag is set); the clean `down -v` teardown is part of the gate. Prints one SKIP line and exits 0 when the docker CLI is absent (Windows dev boxes, Windows CI) — that skip is declared here and enforced on the ubuntu leg instead. Path-gated by the changes job (`docker_code`: `docker/**`, `compose.yaml`, `compose.build-local.yaml`, `scripts/docker_smoke*`, `ci.yml`, `pyproject.toml`) | ci.yml / docker | docker-nas-compose |
| Published wheel smoke | `poe pypi-smoke` (`scripts/pypi_smoke.py`, stdlib): installs the PUBLISHED `corpus-kb` wheel from PyPI UNPINNED into a throwaway venv (tracks whatever is latest at run time; depends on no branch code) and proves the CLI boots on that clean install: `--help` exit 0 with the "Usage" marker, `doctor` exit 0 or 3 (3 is the honest database-unreachable degraded state; no database exists on runners), `demo-kb --help` exit 0. Assertions are string-agnostic by design (exit codes plus one marker; help copy drifts between releases). One SKIP line and exit 0 when PyPI is unreachable (declared skip semantics, the same honesty as docker-smoke). Matrix job on ubuntu/windows/macos under Python 3.13, which also proves the requires-python >=3.11.5 claim past the pinned dev version; the temp venv self-cleans on success and failure. CI value cut (owner ruling 2026-12-06): the job left the PR path — it tests whatever is latest on PyPI, never branch code, so a PR run proved nothing about the PR under review; the identical job body (still `poe pypi-smoke`, still the 3-OS Python 3.13 matrix) runs on the weekly cron with manual dispatch, and a red weekly run names the broken published wheel | weekly-reports.yml / pypi-smoke | chore/pypi-wheel-smoke; weekly schedule 2026-12-06 (CI value cut) |
| Tool-name allowlist lockstep | `poe toolname-lockstep` (`tests/test_toolname_lockstep.py`): `VALID_TOOL_NAMES` in `validate_configs_toolnames.py` derives from the parity catalogue plus `registry.surfaces.SURFACES` (every MCP-kind name; CLI-only and HTTP-only ids stay out), and the test pins exact set equality in both directions — an allowlist entry naming no live MCP tool fails, and a live MCP tool missing from the allowlist fails with its name (#416; the r9 drift class: a registry row landed, its allowlist entry did not). The script-context validate-configs job (PyYAML-only, `corpus_kb` unimportable by design) loads the registry by path and unions its two classified sets; the engine-side test pins that union to the same universe, so the two derivation paths cannot disagree | ci.yml / toolname-lockstep | 416 |
| Config-backend parity | `poe config-backend-parity` (`scripts/config_backend_parity_gate.py`): every config leaf in `get_default_config` + packaged `config.yaml` must be declared in `config_backend_matrix` with backends, behavior, reader; undeclared keys fail both directions; declared readers must contain the key; refusal rows must bind to `backend_gates` tests. Path-gated by the changes job (`parity_code`: the gate's declared input universe — `config.py`, both `config.yaml`s, the two matrix modules, the gate script, `tests/test_backend_gates.py`, `pyproject.toml`, `ci.yml`); a closed gate short-circuits green behind a notice step, and the always-on legs cover the reader-grep half in-process | ci.yml / config-backend-parity | duckdb-parity program 2026-11-22 |
| Dependency float canary | `deps-canary` in dependency-audit.yml (weekly cron, same workflow as the CVE sweep): a fresh UNLOCKED `pip install -e ".[dev,duckdb,postgres]"` plus a fast upstream-coupled suite slice (partitioning, chunking, textbook/pypdf, demo). INFORMATIONAL by ruling: it never runs on PRs, it is allowed to be red, and it gates nothing. A red canary names the float (the `canary-float` artifact pins the exact version set); the fix is a lock-refresh PR, never a workflow change | dependency-audit.yml / deps-canary (weekly cron) | F4 ruling (2026-11-13) |
| Hook fail-open guard | `python3 scripts/check_hook_failopen.py` plus `python -m pytest scripts/test_check_hook_failopen.py -q` in the gate's own workflow file. WORKFLOW-GATE AMENDMENT (2026-12-11): this is the first gate registered under the amended rule — its own workflow (`.github/workflows/hook-failopen.yml`) with path filters on the plugin hooks and the two scripts replaces the poe target, because a poe target would touch `pyproject.toml` and open three path gates on plugin-only PRs | hook-failopen.yml / check | PORT-04 (#745) |
| Latency ceilings (P1-P4) | `poe bench-latency` stays the LOCAL check target (the W2 latency script run with `--check`): cold-start-ready, first-query, per-doc ingest, 10k-doc matrix op, and route p50 must sit at or under the `bench_*` ceilings in `scripts/quality-baselines.json`; ceilings move only down. CI value cut (owner ruling 2026-12-06): OFF the PR path — the flake record (3.2x same-SHA variance on run 47710850021: ingest_doc 289.6 vs the 171.9 seat, rerun-green at 91.8; contention reds on other PRs' seats, run 47525001955) showed the gate measuring the shared runner, not the code — and the same script runs WEEKLY REPORT-ONLY (`scripts/bench_latency.py --write`: one JSON line artifact, exit 0 always, no ceiling exit-fail) | weekly-reports.yml / bench-latency (weekly cron) | master-db W2; weekly report-only 2026-12-06 (CI value cut) |
| Degraded boot gate | `poe boot-latency` (`scripts/boot_latency_gate.py`): two checks in one target. (1) The lazy-import STRUCTURE rule — a stdlib AST scan over `src/corpus_kb` fails on any module-level `unstructured`/`spacy` import (imports inside functions are the sanctioned Wave 0c pattern); deterministic, hardware-free, enforced on every run everywhere. (2) The degraded boot TIMING check — three degraded engine boots (dead embedder host, scratch DuckDB, ready = the status route 200) through the SAME spawn-poll driver as the P1 bench leg (`scripts/_bench_latency_paths.py`, one harness, two gates), p50 at or under `bench_degraded_boot_p50_ms` (pinned from the Wave 0c probe row's band edge; moves only down; the <1 s program target rides Wave 3's cold-import gate). Honest skips print a SKIP line and pass the timing half only (console script off PATH, duckdb absent, fts offline). The CI job runs the same script with `--timing-advisory` — runner hardware is not the recorded reference machine, so the timing reports and the structure rule still enforces (the docker-smoke honesty pattern); the local poe target on the machine whose probe profile is committed enforces both halves. Path-gated by the changes job (`boot_latency_code`) | ci.yml / boot-latency | latency pass Wave 0c |
| Ingest statement-time gate | `poe ingest-writes` (`scripts/bench_ingest_writes.py`): one timed write unit per pass — 8 chunks, 96 statement rows, 58 `shadow_chunks`, 56 `shadow_vectors` (the measured 2,000-chunk-tenant trace shape) — through the real engine seams (`store_chunks_duckdb`, `store_vectors`, `StatementStore`, `ShadowIngestWriter`, the content-sha upsert). The gated metric is STATEMENT time (every `_run_sync` executor span, reads included), the same span the design pass profiled at 2.98 s per 8 chunks; the p50 over five passes holds `bench_ingest_writes_p50_ms` (pinned 300 ms at Wave 2b landing; moves only down). Honest skip (SKIP line, exit 0) when duckdb is absent. The CI job runs the same script with `--timing-advisory` — runner hardware is not the recorded reference machine (the boot-latency honesty pattern); the local poe target on the machine whose probe profile is committed enforces. Path-gated by the changes job (`ingest_writes_code`) | ci.yml / ingest-writes | latency pass Wave 2b |
| Determinism per-op split | Route ordering, RRF fusion order, and search result ordering stay byte-identical; the P3 AMR vector screens (`duplicates_screen`, `outliers_rank`) adopt a documented tolerance of 4 decimals; fixture + harness snapshot re-pins happen ONCE, in the PR that lands the numeric change; a 3-run stability proof (max abs diff <= 1e-4) is part of that PR's tests. Enforcement: the re-pin test in ci.yml / test | ci.yml / test | perf-program W0 (rule), W2-b (first use) |
| Generated-surface import gate (manifest plane) | `poe manifest-import` (`scripts/manifest_import_gate.py`): two checks in one target. (1) The lean-plane STRUCTURE rule — a stdlib AST scan over `src/corpus_kb/manifest` fails on any module-level import outside stdlib + `corpus_kb.contracts*` + sibling manifest modules; the manifest plane (the search family's derived surface adapters, latency pass Wave 3) stays data-only at import, with typer/starlette/handler chains loading in the call path or the owning surface modules; deterministic, hardware-free, enforced on every run everywhere. (2) The cold-import TIMING check — fresh interpreters import `corpus_kb.manifest` (rows + engines + the catalogue validation = the generated-surface import set), in-process time, p50 of five runs after one warmup, at or under `bench_manifest_surface_import_p50_ms` (seat 100 ms, pinned from the quiet-band dev-box samples (slowest 68 ms x the 1.19 headroom, rounded to the band); a later seat move follows the slower-of-samples rule from the CI advisory samples; moves only down) which itself must stay at or under the 300 ms program gate (engine plan Wave 3: cold import <300 ms vs the 1,037 ms hand-written route-table wall). The CI job runs the same script with `--timing-advisory` — runner hardware is not the recorded reference machine, so the timing reports and the structure rule still enforces (the boot-latency/docker-smoke honesty pattern); the local poe target on the machine whose seat is pinned enforces both halves | ci.yml / manifest-import | latency pass Wave 3 |
| Per-op latency ratchet (bench-ops) | `poe bench-ops` (`scripts/bench_ops.py`) stays the LOCAL check target: seven per-op p50 probes (route-register load, DuckDB chunk write, DuckDB entity/relation write, graph batch add, embed-cache codec decode/encode, config load, late-chunk pool — the pool probe skips honestly without the `latechunk` extra) print one JSON line and `--check` compares them with the `bench_ops_*` ceilings in `scripts/quality-baselines.json`; ceilings move only down, in the PR that speeds the measured op. CI value cut (owner ruling 2026-12-06): OFF the PR path — the windows leg (whose store-backed probes skipped honestly under `CORPUS_KB_BENCH_OPS_SKIP_DUCKDB=1`: the runner temp FS runs the write-path probes pathologically slowly, artifact nulls for the store keys) and the macos leg (the earlier owner amendment made Apple Silicon first-class) are DELETED, and the ubuntu reference leg runs WEEKLY REPORT-ONLY — `scripts/bench_ops.py --write`, one JSON line artifact, exit 0 always, no ceiling exit-fail. The reds the gate produced were runner-contention artifacts, not catches: entrel_write 890.7 vs the 637.0 seat went rerun-green at 522.5 with zero code change (runs 47516142002, 47540539867 — three red rounds in two days), and the #684 re-seat chain raised seats 21-69% in one day to stop the noise. The screen stage split (load / convert / solve under `CORPUS_KB_BENCH_STAGES`) stays report-only; the gated screen ceiling stays `bench_matrix_op_p50_s`; a platform-specific row must still be measured on its matching leg | weekly-reports.yml / bench-ops (weekly cron, ubuntu reference only) | perf-program W0 (report-only W0-a, enforcing since W0-b); weekly report-only ubuntu-only 2026-12-06 (CI value cut) |
| Default-feature honesty | `poe default-features` (`tests/test_default_features_honesty.py`): walks every `enabled` flag in `get_default_config()` AND the packaged `config.yaml`; every ON feature must have a `config_backend_matrix` declaration row and an `enabled: true` + `backend: null` block fails the PR (owner ruling 2026-11-27: no feature silently dead at default — this kills the reranking `enabled: true` + `backend: null` state; the honest disabled default landed with the models family, W1-d). The ON set must agree between the defaults file and the packaged config. Runs extras-less (the boot-honesty contract it guards). Lands: perf-program W1-d; the reranking enablement decision finalizes with W3-g | ci.yml / default-features | perf-program W1-d |
| Footprint probe (F0) | `poe footprint` (`scripts/footprint_probe.py` + `footprint_*` helpers, stdlib + psutil): the moving-parts design's measuring instrument, no behavior changes. Three legs, each a fresh venv with the built wheel — BARE (fake `ollama` binary logs argv and exits 1; a stdlib recording proxy relays only the package index and answers 502 for every other host; install, `setup`, `start`, one ingest, one search under `CORPUS_KB_UI_OPEN=0`, plus one E8 variant start without the guard), PRESENT (stub Ollama answers `/api/tags` + `/api/embed`; the fake binary is the pull counter and its log must hold no `pull`; weight-cache markers, the DuckDB extension cache, and the spaCy model the leg's own unstructured pins are pre-filled in a declared bootstrap; `0 pulls / 0 installs / 0 downloads` asserted), IDLE (60 s of silence; the reserved `server_info` identity reports the gateway read counter before and after). It prints one table (leg, metric, value, ceiling, verdict) and one report JSON per leg. Gated rows: counts exact (processes started, tree children, foreign listening ports, outbound requests, bypasses, model bytes, PRESENT zeros, corpus-kb process count at start), bytes/seconds under wide `_max` ceilings that only ratchet down, all in the `footprint` block of `scripts/quality-baselines.json`. Direct egress enforcement: the design's 'runner rejects direct egress' is implemented as a psutil audit (non-loopback TCP from the leg's tree outside the declared hosts fails the leg), because hosted runners cannot firewall; DuckDB `INSTALL` to `extensions.duckdb.org` is declared direct egress (duckdb issues 22497/3836), measured and reported, never silently allowed. Search beside the live DuckDB store fails its open today (the budget table's own note; F3 fixes it) — recorded, not gated. First ingest's spaCy model download (`github.com` + its `release-assets.githubusercontent.com` redirect target, the pinned section-5 row) is the ingest stage's declared allowlist; the site-packages bytes it writes are gated with a wide ceiling. SKIP: PyPI unreachable prints one SKIP line and exits 0 (pypi-smoke honesty). Workflow/job: WEEKLY REPORT-ONLY since the CI value cut (owner ruling 2026-12-06): the windows leg is DELETED (macOS was already excluded per the design brief) and the ubuntu leg runs `python scripts/footprint_probe.py` WITHOUT `--check` — the table still prints per-row verdicts and the per-leg report JSONs land as the artifact, but the run exits 0 no matter what; `poe footprint` stays the local `--check` target. No PR path gate remains (`footprint_code` retired with the job). Lands: moving-parts design F0; weekly report-only ubuntu-only 2026-12-06 (CI value cut) | weekly-reports.yml / footprint (weekly cron, ubuntu only) | moving-parts F0; weekly report-only 2026-12-06 (CI value cut) |
| Law 2 provision ratchet (F1) | `poe capability-gate` (`scripts/capability_gate.py`, stdlib): reads the AST and counts provision CALL SITES of the moving-parts design's 12 section-5 patterns (`pip install` argv + pip-API form, `ollama pull`, `docker pull`, `docker compose up`, `INSTALL` sql, `snapshot_download`, `hf_hub_download`, `from_pretrained`, `apt-get install`, `git clone`, `uv sync`) OUTSIDE `src/corpus_kb/registry/capabilities/`; the count is a ratchet against `capability_gate.call_sites_max` in `scripts/quality-baselines.json` — recorded at F1 landing (19 sites: the from_pretrained loader family, the plugin engine's git clone + uv sync, the layout pip argv forms, the W1-d pull site, one INSTALL sql, one apt-get), ceiling moves DOWN only, 0 at the end of the program. Scope: shipped runtime Python (`src/corpus_kb/` minus `registry/capabilities/`, `plugins/corpus-rag/` minus `tests/`); tests and the measuring scripts never run on a user machine. No skip semantics: the gate is stdlib AST over committed files and always runs. Lands: moving-parts design F1. AMENDMENT (degraded program W4-6): the same gate gains a stdlib-AST key-lockstep — every `Row(...)` construction in `src/corpus_kb/registry/capabilities/` declares `ollama_class`/`needs_vectors` with contract-valid values (missing key = undeclared row, key outside the Row contract = stray key, both fail), and the pinned `_BRIDGE` op names in `op_classes.py` must be catalogue op names AST-extracted from `contracts/catalogue*.py`; the derivation's full per-op set equality (annotations == catalogue, both directions) rides the unit tests (`tests/test_capability_gate.py`, `tests/test_capability_block.py`) because the CI gate job installs no project deps. No new poe target, CI job, or map row | ci.yml / capability-gate | moving-parts F1; amendment degraded W4-6 |
| Arena read gate (probe + recall parity) | `poe arena-probe` (`scripts/arena_gate.py`): two checks in one target. (1) The STRUCTURE half — hardware-free, enforced on every run everywhere: the kernel-binding drift contract (a stale or missing `machine.json`/`kernel_bindings.json` re-derives to the default binding and never raises), the derivation determinism contract (one tenant table derives byte-identical arena files on a second pass), and the envelope row-shape contract (arena arm rows carry exactly the SQL arm's keys, no new envelope keys). (2) The TIMING + RECALL half — reference machine only (a corpus DuckDB with real stored embeddings is required; `CORPUS_ARENA_GATE_DB` names it, else the gate prints one SKIP line and exits 0 for this half): derive the arena from a fresh COPY of that database (originals are never mutated), then top-10 BLAS read p50 at or under `bench_arena_read_p50_ms` in `scripts/quality-baselines.json` (pinned from the dev box at landing; moves only down; program gate 40 ms), plus recall parity SQL-vs-arena on the corpus's real stored vectors (recall@10 and max score delta pinned in the same baselines file; synthetic random matrices are banned as query sources — they are tie-confounded). The CI job runs the timing half with `--timing-advisory` (no corpus on runners — the boot-latency honesty pattern) while the structure half still enforces | ci.yml / arena-probe | latency pass Wave RA + Wave 1 |
| Arena write gate (mapped write p50 + write lifecycle) | `poe arena-write-gate` (`scripts/arena_write_gate.py`): two checks in one target. (1) The STRUCTURE half — enforced on every run everywhere, no skip semantics: write-through visibility (a sink-written row is answerable before any re-derive, at score parity with the SQL arm), restart catch-up (with the process caches dropped, the delta extends from `chunks_vectors` — inserts land, deletes tombstone), compaction idempotence (a second compact derives byte-identical matrices and resets the delta), and delta byte-determinism (the same write sequence, the same bytes; D1-D10). (2) The TIMING half — runs always (no corpus database and no model take part; the owner parity ruling: the write path is model-independent, so one number covers model-up and degraded modes): mapped write p50 at 106k x 2560 at or under `bench_arena_write_p50_ms` in `scripts/quality-baselines.json` (pinned from the dev box at landing; moves only down; program gate 0.1 ms/vector). The CI step rides the existing arena-probe job (which the dorny `arena_code` filter arms on the kernels, the arena arms, and both gate scripts) with `--timing-advisory`, while the structure half still enforces | ci.yml / arena-probe (write step) | latency pass Wave 1c |
| Kernel-binding drift gate | `poe kernel-bindings` (`scripts/kernel_bindings_gate.py`, stdlib only): the binding-reader contract, hardware-free, enforced on every run everywhere. A matrix of fixture trees proves each rule: both files missing re-derives to the default binding; a stale `machine.json` `schema_version` re-derives, never fails; a fingerprint mismatch between the two artifacts re-derives; valid artifacts hand the recorded `vector_scan` choice to the runtime; malformed JSON re-derives; the Wave 5 known variants (`numba_int8_avx2`, `vram_int8_fused`) pass the reader while a variant outside the known set re-derives. Every case returns the default binding with an honest note instead of an error — a machine whose probe result is old or absent still runs (the design §4 fallback) | ci.yml / kernel-bindings | latency pass Wave RA |
| Skip-means-green | Declared-skip rule across gates: a job that cannot run its substance (absent dependency or closed path gate) exits 0 ONLY with one explicit SKIP/notice line naming the missing condition, and its skip semantics are declared in its own map row; a skipped job is INVALID evidence, not a pass (branch protection counts a skip as passing, so the map row is the only record the skip was honest). Applies today to (CI value cut 2026-12-06: the bench-ops windows store-probe skip and the bench/footprint closed-gate short-circuits retired with their jobs): docker-smoke (no docker CLI), pypi-smoke (PyPI unreachable, weekly schedule), the closed-path-gate notice-step short-circuits (coverage, warning-ratchet, UI e2e upstream-skip rule), arena-probe (timing half skips on a runner with no corpus database; the structure half still enforces), and kernel-bindings (no skip semantics: the fixture matrix is stdlib and always runs). Any NEW job adding skip semantics must extend this row in the same PR (companion to rule 10); an undeclared skip or a skip without a printed reason = finding, fix required | map-only (spans existing CI jobs) | perf-program rider 2026-12-04; carried by F0; arena rows added latency pass Wave RA |

Surface exemption, models family (perf program W1-d): `models_pull` /
`models_list` / `models_use` deliberately ship on THREE surfaces only —
MCP, CLI, and HTTP; the socket spec stays off (the demo-load precedent:
an operator command must never sit on a request path), and this
paragraph is the rule-1 exemption record.

Warning-ratchet environment note (#321): a non-pinned Python can print one
`google.api_core` `FutureWarning` during the suite run. It is an environment
notice, not a `corpus_kb` warning: it enters through the `google` library
import chain (upstream `google-api-core` warns on import once the running
Python is within a year of its end of life; the 3.11 window opened
2026-10-24). The pinned measurement environment does not show it, so the
`pytest_warnings` ceiling stays 0. Do not add a `filterwarnings` ignore for
it: a message-matched filter would hide real `api_core` warnings.

Sub-ms probe ceilings (W2 closeout amendment): the single-sample ceiling
formula — one reference sample, ×1.15–×1.19 headroom — applies to
seconds-scale rows only (the `bench_*` latency ceilings). It does not
transfer to sub-ms `bench_ops_*` rows. A shared 2-vCPU runner can swing a
sub-ms probe by ~92 percent between samples of identical code (W2-a
precedent: three samples, 0.0439 / 0.0572 / 0.0843 ms, same code). A
sub-ms ceiling needs wider headroom or a median over repeated samples.
Do not set one from a single sample at ×1.15.

Ms-scale probe ceilings (W3 application record): W3 set the ms-scale
`bench_ops_*` rows from observed CI samples of the shipped code. The
applied formula: slower of the observed CI samples × 1.19, rounded UP
at the row's own decimal convention (one decimal on the ms-scale
rows), and never below any observed CI sample. A later slower sample
re-seats the row (W3-a: the 173.6 pin failed at 197.5434, so the row
moved to 235.1). W3-b, W3-c, and W3-e applied the same rule to their
rows. The seat policy — how many samples set a row — stays open,
pending an owner ruling. This paragraph records the formula as
applied; it does not set a sample-count policy.

Rule for future waves: every new gate is (a) a `poe` target and (b) called by
a CI job. It is also (c) documented in this table and in `AGENTS.md`. A gate
that exists only locally is not a gate. WORKFLOW-GATE AMENDMENT (PORT-04,
issue #745, 2026-12-11): a gate may instead be its own workflow file plus its
script test, with no `poe` target and no pyproject.toml change — the
`hook-failopen` gate in `.github/workflows/hook-failopen.yml` is the first
gate registered under this amendment. The amendment keeps `pyproject.toml`
untouched so path gates keyed on it stay closed on plugin PRs.

### Locked installs and the float canary (2026-11-13, owner ruling)

CI installs are lock-pinned; a scheduled canary detects upstream drift;
PR reds come from the lock, never the float.

- The three test legs (ubuntu, windows, macos) and the warning-ratchet
  leg install with `uv sync --locked` plus their extra sets. The
  audited artifact (`uv.lock`) is the tested artifact. `--locked`
  fails on a stale lock, so a dependency edit without a lock refresh
  is a red PR, not a silent float.
- `deps-canary` (dependency-audit.yml, weekly cron) is the drift
  detector named above: a fresh UNLOCKED install plus a fast
  upstream-coupled suite slice. It is INFORMATIONAL. It never runs on
  PRs, it may be red, and it gates nothing. A red canary is the
  signal to review the float and refresh the lock on purpose.
- Policy, next to the audit-deps map row: a red audit-deps requires a
  fix PR or a `uv.toml` written-reason row. A bare red master is a
  program violation.

### Bench seats left the PR path (2026-12-06, owner ruling)

One weekly cron (`weekly-reports.yml`) re-measures what the PR path
used to enforce: bench-latency, bench-ops (ubuntu reference), footprint
(ubuntu reference), and the PyPI wheel smoke. The bench and footprint
jobs run report-only: they write their artifacts and never exit-fail.
The `poe` check targets stay untouched for local use. The reds these
gates produced were runner-contention artifacts — three rerun-to-green
rounds in two days, and seats raised 21-69% in one day to stop them —
not defect catches. The ui-e2e needs chain also lost its `test-ubuntu`
wait in the same ruling, so the smoke no longer queues behind the long
ubuntu leg.

Seat policy for ms-scale ceilings (same ruling): a new millisecond
seat in `scripts/quality-baselines.json` takes the slowest of three
observed CI samples on the reference runner. It never sits below any
observed sample. The seat is that slowest sample times 1.19 headroom,
rounded up at the row's own decimal convention. With one sample only,
the existing slower-of-samples rule applies to the samples that exist.

### Zero UX regression (2026-12-06, owner ruling)

The CI value cut removes no UX gate. The binding UX gate set stays
per-PR and enforcing: ui-e2e (Playwright + axe on a live server), the
ui job (bundle budget, vitest, licenses, manifest), `pytest -m ste`
plain-English strings, and persona-meter. No UX gate may move to a
schedule, drop to report-only, or be removed without a new owner
ruling.

### Perf W3-f execution record: the retrieval fusion round-trip pushdown (2026-12-05)

`research/retrieval.py` fused the unit/exchange arms through
`corpus.rrf_fusion` SQL — the last SQL fusion call site. W3-f moved it onto
the in-process port (`handlers/query_fusion.rrf_fuse`), so NO fusion SQL is
issued anywhere in the codebase; Postgres and DuckDB share ONE fusion
(`retrieval._rrf`), and the `missing_rrf_fusion_error` helper is removed
with its failure mode (a missing migration can no longer break research
search). Measured on a live Postgres 16.14, per-query 3-fusion chain at
retrieval defaults (150+150 arm rows, 50% overlap), p50 of pass medians:
SQL path 12.67/16.85 ms vs shipped in-process path 5.45/4.67 ms on the
production fixture (-57%/-72%); the SQL-keeping alternative ("carry
metadata through the SQL") measured at-or-worse than baseline in both
passes and was rejected — the round trip is the cost, the re-attach tail
is noise. Byte identity: repr-identical output and bit-identical scores
against the live SQL function on four fixtures, plus the live-PG parity
suite (`tests/test_rrf_sql.py`) green. Ratchet: no gated row applies
(recorded cause — the retrieval round trip sits inside P1 first-query; if
`bench_first_query_p50_s` measurably drops on the reference runner, IT
lowers instead). Artifacts: docs/research/perf-w3f/ (before/after probe
JSONs, notes.md with derivations).

### The derived-index/kernel plane (latency pass Wave RA, 2026-12-17)

The engine latency pass adds one plane to the layering law. The arena
(read/write kernels over the derived tensor index) lives BETWEEN handlers
and storage: import direction `handlers -> kernels -> storage`. A kernel
imports numpy and Arrow for its math and takes its storage connection as
an injected argument; it never imports handlers, tools, api, or the CLI.
The import-linter contract `storage must not import the kernel plane`
pins the downward direction, and `kernels must not import the surface or
orchestration packages` pins the upward one. Both run inside `poe
lint-imports` (ci.yml / lint) — no new poe target for the layer rule
itself; the two gate rows below carry the rule-10 wiring for the new
checks.

Layer rule amendment (rule 5): `api -> tools -> handlers -> kernels ->
storage`. Storage keeps owning every durable fact: `chunks_vectors` stays
the source of truth, the arena is a derived index, and a crash or a
delete of the arena files loses nothing (a re-derive rebuilds them from
the table).

One-envelope amendment (rule 3): the arena read emits the SAME envelope
keys as the SQL path on all four surfaces. No new keys, no new note keys;
the parity catalogue's `ALLOWED_EXTRA` map stays unchanged. The arena arm
returns rows shaped exactly like the SQL arm's rows and the fusion, the
reranker, and the envelope builder cannot tell which arm served. The
`vector_index_mode` honesty value stays `exact_scan` on the DuckDB lane:
the BLAS read is an exact scan over the full tenant matrix, not an
approximation.

Three gates ride this plane (rule 10, rows above): `poe arena-probe`
(the arena read numbers plus recall parity on real embeddings), `poe
arena-write-gate` (Wave 1c: the mapped write p50 plus the write-side
lifecycle — write-through, restart catch-up, idempotent compaction,
delta determinism; the write path stays model-independent), and `poe
kernel-bindings` (a stale `machine.json` schema re-derives the kernel
bindings, never fails).

## Issue mapping

- #84–#86, #80, #76 stay open (feature work, credential-gated; not this program).
- #22/#23 (governance, firecrawl-mcp-server) predate this repo's scope —
  propose closing as out-of-scope in the Wave 5 PR.
- New issues opened per wave for any deferred defect found on the way.
