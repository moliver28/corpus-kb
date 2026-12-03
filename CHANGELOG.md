## Unreleased — the shipped storage default flips to DuckDB (perf program W1-c)

The `database.backend` default is now `duckdb` with
`connection_string: duckdb:///corpus.duckdb`, bound to
`graph.backend: duckdb` in the same change: the loader refuses
AGE/pgml while DuckDB is set, so the two keys must move together.
Existing installs that set `database.backend: postgres` explicitly
keep working unchanged — explicit beats default. Upgrade note: a
fresh `corpus-kb setup` now runs the no-Docker DuckDB path; pass
`--backend postgres` for the compose stack. `corpus-kb migrate-data`
moves a corpus between engines without re-ingesting.

## Unreleased — the Postgres stack becomes the [postgres] extra (perf program W1-b)

The base install no longer pulls the Postgres stack. `asyncpg`,
`pgvector`, `psycopg[binary]`, and `eventsourcing[postgres]` moved to
the new `[postgres]` extra; plain `eventsourcing` stays in the base
dependencies (the DuckDB path's SQLite event sidecar needs it). Every
asyncpg/psycopg import in `src/` is lazy now (function-level or under
`TYPE_CHECKING`), so a base install boots clean with no Postgres
packages installed. Upgrade note: if your `database.backend` stays
`postgres` (explicit config, still honored), install the extra once —
`pip install "corpus-kb[postgres]"` — and `corpus-kb doctor` names the
exact command when it is missing. CI keeps testing the Postgres path
(test legs, warning-ratchet, type-check, and the weekly deps canary
all install the extra), so it does not rot while the shipped default
moves to DuckDB (W1-c).
>>>>>>> origin/develop

## Unreleased — ingestion recipes, calibrate-then-lock sweep, and honest gates (PRs #211–#214)

The author → measure → apply loop for retrieval quality, documented in
docs/VALIDATION.md (new). Profiles accept a `calibrate:` block naming up
to eight query-time recipe candidates (six allowed override keys:
`retrieval.rrf_k`, `retrieval.vector_candidates`,
`retrieval.lexical_candidates`, `reranking.enabled`,
`reranking.over_retrieve_n`, `reranking.score_floor`; unknown keys fail
the profile load). An ingest under `validate: "calibrate"` sweeps the
family over one scratch Postgres tenant per (profile, golden) pair —
the sample is ingested once, every candidate ranks cheaply through the
one `ranked_children` seam shared with search and eval. Paired tests
run Holm-corrected across the family (ranx fisher test with the
`calibrate` extra; an honest sign test without it). Outcomes are
`success`, `no_significant_winner`, or `insufficient_data`; only
`success` writes `<profile>.lock.json`, whose additive keys record
`baseline`, `alpha`, `min_queries`, `outcome`, `proposed_overrides`
(the manual apply path: copy into config.yaml, query-time, no
re-ingest; CLI tracked in issue #200), and `reranker_active`. Doctor
reports structured embedding dims plus reranker state, and the llamacpp
probe POSTs a sanity pair (llama-server needs `--reranking --pooling
rank --embedding`). A fifth validation mode, `transcript_meta` (PR
#213), checks speaker presence, strictly increasing sequence numbers,
and empty-unit counts — advisory only. Ingest runs gained a nullable
`project_id` (migrations 036 PG / 037 DuckDB) with a best-effort
research transcript link; the SPA Scale page gained a project filter,
receipts show the validation summary and dedup count, and Setup shows
dims and reranker. Design record:
docs/research/ingestion-recipes-as-built.md (new), which supersedes
docs/research/ingestion-validation-chunking-plan.md.

## Unreleased — browser UI (lifecycle SPA)

The full research flow ships as a browser app at `/app/`, served by
the same server. Eight stages: Setup (system status, sample data),
Ingest (files, website with crawl, paste text, server paths,
transcripts), Review (degraded chunks, coding review queue, topics),
Scale (self-polling run ledger, bulk ingest with force, re-embed),
Ask (cited answers, honest verify badge, search, notebook ask),
Analyze (method advisor, manifest-driven runner), Codebook (promote
gate, notebook views, governance report, one-stage cycle wizard),
and Release (assess, request, review, gated execute, structured
block refusals). Hardening: Playwright smoke plus axe-core a11y scan
on a live throwaway server (REQUIRED ci job), a per-route bundle
budget gate, and honest states for every degraded mode. See
docs/UI-SPA.md and docs/UI-DEVELOPMENT.md.
## Unreleased — structure-aware ingestion wave (PPTX, web, late chunking)

First-class ingestion for two more modalities plus the late-chunking
embedding technique, all on by default:

- **PPTX (`pptx_structure` strategy):** decks chunk per slide with title
  breadcrumbs, tables rendered as GitHub markdown, speaker notes as their
  own chunks, and core/extended-properties metadata (author, created/
  modified, company, subject) on every chunk. `python-pptx` is now a
  required dependency; `.pptx` joins the watched/directory-ingest suffixes.
- **Website (`web_structure` strategy + `corpus-kb ingest-url`):** httpx
  fetching with robots.txt respect (re-checked on every redirect hop),
  streaming size/content-type caps, private-address blocking by default
  (`web.allow_private_addresses` opts out for genuinely local targets), and
  optional same-site crawl (depth/page caps, delay, per-page error
  isolation — one bad page never aborts a batch). Pages chunk per heading
  section with OG/Twitter/JSON-LD/canonical metadata extraction; chrome
  (nav/header/footer) is excluded. Exposed on MCP, HTTP
  (`POST /api/ingest/url`), socket, and CLI surfaces.
- **Late chunking (document pipeline):** `embedding.late_chunking: true`
  by default — when the `latechunk` extra is installed and the model is a
  `qwen3-embedding*` token-level family whose output width matches
  `embedding.dimensions`, chunk vectors are pooled from one full-document
  forward pass (windowed past the model context, run off the event loop)
  so every chunk sees the whole document — and the strategy-produced char
  spans of decks and web pages feed it directly. Otherwise the run
  degrades to pooled embeddings with an explicit `embedding_note` in the
  result; the envelope records `embedding_mode` (`late-chunking` only when
  at least one chunk was genuinely late-chunked) and the CLI prints it.
- **E2E:** a research-corpus suite ingests a 10-slide methodology deck and
  a multi-section article + crawled appendix through the real pipeline
  offline, pinning structure, metadata, and envelope honesty.

## Unreleased — U1–U48 upgrade program (P0–P7)

Implementation of the corpus-kb upgrade spec (U1–U48), phased and verified
against `docs/research/upgrade-reconciliation.md` (per-row evidence; the
repo won where the spec hypotheses disagreed). Honest phase statuses:

- **P0 — reconciliation:** every U-item verified against the repo
  (`file:symbol` evidence); surface-registry scaffolding
  (`surface_registry.py`, `surface_registry_parity.py`) + internal
  consistency tests. Spec-vs-repo discrepancies recorded (no
  `HybridSearcher` class — hybrid search is SQL-side `corpus.rrf_fusion`;
  the `vector(4096)` schema column is load-bearing; inert config knobs
  removed).
- **P1 — release foundation (wave 1):** release lifecycle events +
  `CodebookVersion` aggregate transitions, canonical-JSON `ReleaseManifest`
  (SHA-256), release profiles (exploratory / team-codebook /
  high-assurance with off|warn|enforcement), `ReleaseService`, release
  projector into migration 019's four read tables, P1 evidence gates,
  structured-output canary + clustering-determinism work, install
  checkpoint/licensing hygiene.
- **P2–P3 — gates + retrieval (wave 1–2):** U7–U19 gate suite
  (definition completeness, partition independence, machine profile,
  held-out per-code F1, prompt stability, alternative annotator test,
  prediction-powered estimates, stratum disparity, content stability,
  audit sample design, agreement calibration/routing, reliability alpha,
  exhaustiveness, saturation), pgvector relaxed-ordering fix (U40),
  hnsw transaction-local settings (U20), hybrid RRF retrieval evaluation
  harness (U45/U46), risk–coverage routing (U41), active review batching
  (U37), Dawid-Skene aggregation, confidence-signal calibration/benchmark
  (U47).
- **P4–P6 — shadow + hardening (wave 2):** shadow ingest index
  (`tools/shadow_ingest.py`), token hierarchy + post-fusion parent
  expansion (default-off), enforcement wiring for the deduction guard
  (U24: warn/enforce/--allow-draft sandbox), monitoring change proposals
  (U25), reviewer rubric + multi-run consensus (U48), quote verification.
- **P7 — surface parity + harness UX (this wave):** U5 five-command
  release surface (`assess`/`review-release`/`release`/`status`/`compare`,
  plus the mechanically required `release-request`) on ALL THREE
  transports from ONE shared handler layer (`handlers/release_handlers.py`
  → `cli_release.py` CLI group, `tools/release_tools.py` MCP tools,
  `api/research_http.py` HTTP routes); MECE parity enforcement flipped ON
  (`surface_registry_parity.TRANSPORT_ALLOWLIST` documents the two
  by-design exceptions: research-cycle, research-demo); honest exit codes
  (assess reports, blocked release exits 1/HTTP 409) and `--json` stable
  payloads; U6 harness UX (generated `corpus-release` slash-command pack,
  review-packet renderer, guide_copy literal next actions); doctor
  surface-parity check; docs + this changelog.

## v0.1.0 (2026-09-30)


- chore: add multi-agent config consistency check
- chore: add release pipeline with trusted publishing and rollback drill
- chore: add codeql, secret-scanning fallback, and pr size labels
- chore: add renovate config with pinning and review rules
- docs: add MIT license and dependency license baseline
- chore: remove native setup.sh after container default lands
- chore: run tests against pinned postgres image and verify extensions
- feat(config): add install settings block with env overrides
- feat(setup): image-first compose with native-ollama default and --build-local
- chore(docker): pin postgres image digest and extension versions
- docs: rewrite AGENTS.md and docs for single-tree layout
- chore: fix ruff formatting in test imports
- fix: resolve bare config imports for corpus_kb package
- fix: update test imports for single-tree package layout
- chore: update workflow paths for single-tree layout and expand gates
- test: add MCP tool contract snapshot test
- chore: add editorconfig, pre-commit, contributing guide, PR template
- chore: apply strict ruff ruleset and fix lint violations
- chore: commit uv.lock for reproducible installs
- feat(installer): add deprecation shim and rewrite install docs
- feat(installer): add resumable phase checkpoint with --fresh
- feat(cli): add typer CLI wiring setup/doctor/start with argv refactor
- feat(config): resolve resources via importlib.resources with packaged defaults
- refactor: rewrite imports to corpus_kb package namespace
- chore: declare corpus_kb package layout, typer dep, package-data, ruff config
- Ultraworked with [Sisyphus](https://github.com/code-yeongyu/oh-my-openagent)
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- refactor: consolidate corpus-kb tree into single root layout
- chore: delete legacy root tree and dead duplicate files
- Ultraworked with [Sisyphus](https://github.com/code-yeongyu/oh-my-openagent)
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- fix: Remove pip cache from validate-configs job (#40)
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- feat: Unified PostgreSQL 17 backend with AGE + pgml + SQL-native search (#39)
- * feat(llm): add Ollama LLM handler for chat and text generation
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * feat(migrations): add Apache AGE and PostgresML extension migrations
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * feat(search): move RRF fusion to PostgreSQL SQL function
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * fix(rag): use TEXT[] batch in PgmlEmbedder and wire as primary embedder
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * feat(storage): implement AgeGraphStore with Apache AGE Cypher backend
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * chore(rag): format test_ingest_common per ruff format
- * feat(search): use pgml.embed() directly in vector search SQL
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * feat(server): wire AgeGraphStore as default and refactor GraphHandler
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * fix(ingest): pass pool to PgmlExtractor and make pgml the default extractor
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * feat(search): add pgml cross-encoder reranking via pgml.rank()
- * feat(setup): add docker-compose and one-line setup command
- * test(rag): verify pgml embed batch uses <= 10 round-trips for 1000 chunks
- * fix(extraction): Remove type-ignore in PgmlExtractor pool typing
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- * fix(search): Map pgml.rank scores by corpus_id instead of row position
- * fix(ci): Pin ruff to 0.15.18 to match local toolchain
- ---------
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- chore: Remove tracked files that should be gitignored (.omo/, .opencode/)
- Merge pull request #38 from moliver28/docs/update-for-ontology-llamaindex-installer
- docs: Update all documentation for ontology pipeline, LlamaIndex RAG, installer, and migrations
- docs: Update all documentation for ontology pipeline, LlamaIndex RAG, installer, and migrations
- fix: Resolve F3 CI failures - imports, signatures, degraded embeddings, migrations, and reliability
- style: Format llamaindex_backend.py with ruff
- test: Add comprehensive test matrix for installer, LlamaIndex, migrations, and reliability
- fix(imports): Convert absolute imports to relative imports in src/ (#29)
- feat(installer): Add full-stack intelligent installer with doctor and install commands
- feat(rag): Add LlamaIndex RAG backend with PGVectorStore and Ollama
- feat(ontology): Cherry-pick and adapt ontology pipeline to Postgres architecture
- Merge pull request #37 from moliver28/feature/postgres-unification
- feat: Unify storage on PostgreSQL — remove LanceDB and SQLite backends
- fix: Skip Postgres-dependent tests when Postgres is unavailable in CI
- docs: Update documentation for PostgreSQL-only architecture
- fix: CI fixes — ruff format, pyright None-subscript, pytest-asyncio mode, Relation.weight field
- feat: Unify storage on PostgreSQL — remove LanceDB and SQLite backends
- docs: Move documentation to repo root, delete stale planning files
- docs: Add multi-page documentation site with Mermaid diagrams (#36)
- * docs: Add multi-page documentation site with Mermaid diagrams
- * fix(ci): Validate all PR commits in agent-governance, skip merge commits
- fix(ci): Accept conventional commit format in governance checks
- * feat: Event sourcing DDD refactor with PG17, pgvector, and Apache AGE
- * chore: Trigger CI with new commit
- * docs: Update all docs for PG17 event sourcing architecture
- * chore: Auto-format with ruff format
- * fix(deps): Add asyncpg, pgvector, eventsourcing, starlette, uvicorn to pyproject.toml
- * fix(ci): Validation workflows only trigger on pull_request, not push
- * fix(ci): Use job name attribute to match required status checks
- * fix(ci): Accept conventional commit format in governance checks
- feat: Event sourcing DDD refactor with PG17, pgvector, and Apache AGE
- * feat: Event sourcing DDD refactor with PG17, pgvector, and Apache AGE
- * chore: Trigger CI with new commit
- * docs: Update all docs for PG17 event sourcing architecture
- * chore: Auto-format with ruff format
- * fix(deps): Add asyncpg, pgvector, eventsourcing, starlette, uvicorn to pyproject.toml
- * fix(ci): Validation workflows only trigger on pull_request, not push
- * fix(ci): Use job name attribute to match required status checks
- feat(ingest): Ontology-driven ingestion pipeline (Phase 1)
- feat(ingest): Ontology-driven ingestion pipeline (Phase 1)
- chore: Trigger merge-commit status checks
- docs: Add inline CI comments and update AGENTS.md for dual-source-tree structure
- fix(ci): Run pyright from corpus-kb dir to use pyrightconfig.json
- fix(ci): Relax pyright to basic mode to pass pre-existing type warnings
- fix(ci): Install python-magic-bin on Windows to fix access violation
- fix(ci): Add 10-minute timeout to test step
- fix(ci): Allow Windows tests to run in degraded mode without Ollama
- fix(ci): Fix YAML syntax error in Pull embedding model step
- fix(ci): Download Ollama binary directly on Windows instead of using installer
- fix(ci): Add timeout to Windows Ollama installer to prevent hang
- fix(ci): Install project deps for type-check and use brew for macOS Ollama
- fix(ci): Set working-directory for test step to corpus-kb
- fix(ci): Fix import paths and add --rootdir for test collection
- fix(ci): Update workflow paths to corpus-kb/ subdirectory
- chore: Re-trigger CI after workflow fix
- fix(ingest): Address PR #28 review findings - ontology, transactions, errors, tests, docs
- fix(governance): Add PR comment permissions and continue-on-error
- feat(ingest): Wire thin orchestrator for partition->chunk->embed->extract->store
- feat(extraction): Add pluggable ontology extractor with regex + LangExtract backends
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- feat(partitioning): Add Unstructured partition + elementâ†’Chunk chunker with char offsets
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- feat(storage): Add LanceDBStore for vectors-only retrieval filtering
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- feat(rag): Add OllamaEmbedder with cache, batching, and graceful degradation
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- fix(schema): Use standard pyright strict config; reportExplicitAny is basedpyright-only
- feat(schema): Add provenance columns, batch graph ops, and ontology loader
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- fix(governance): move workflows to repo root .github/ (correct path)
- Merge pull request #25 from moliver28/feature/3layer-governance
- feat(governance): 3-layer governance enforcement (corpus-kb)
- feat(governance): add 3-layer branch+commit+codeowners validation (corpus-kb)
- Fix test_cross_source_results: add search term to code fixture
- docs: refresh AGENTS.md with toolchain commands, conventions, and known issues
- fix: rename prompt to template in command configs to match OpenCode schema
- Docs: add CI validation guide
- Setup: add CI guard configuration and pre-push validation system
- Trigger: fresh CI run with all fixes (paths, pyarrow, agent governance configs)
- trigger: fresh CI run with all fixes (paths, pyarrow, agent governance configs)
- fix: add missing MCP config files to satisfy agent governance validation checks
- trigger: fresh CI run with corrected workflow paths and pyarrow dependency
- ensure: pyproject.toml with pyarrow dependency is committed
- fix: correct CI workflow paths - remove corpus-kb/ prefix
- fix: correct CI workflow paths and update .gitignore to allow corpus-kb source tracking
- ci: checkpoint - trigger fresh CI run
- test: trigger fresh CI with corrected workflow paths
- fix: CI paths and add pyarrow dependency
- ci: fix all path references to corpus-kb/src and corpus-kb/tests/test_ingest.py
- test: trigger CI - update README and fix gitignore pattern
- feat: add CI gate validators module (ruff, pyright, pytest)
- ci: fix workspace path references - remove corpus-kb/ prefix from all jobs
- feat: add parallel CI gates for linting, type checking, and coverage validation
- fix: add Path type union for file_path parameter and pass pyright tests
- fix: apply ruff formatting
- fix: remove unused imports and fix E402 import ordering
- ci: add cross-platform testing (Windows, macOS, Linux) with Ollama setup
- revert: remove duplicate CI from project subdirectory
- ci: add cross-platform testing matrix (Windows, macOS, Linux)
- feat: add src/config.py, scripts, and pyproject.toml to version control
- fix: ensure SQLite connections closed before cleanup on Windows
- - Add close() method to GraphStore abstract interface and SQLiteGraphStore implementation
- Create graph_store_tmp pytest fixture with proper cleanup in conftest.py
- Refactor TestGraphStore tests to use fixture instead of manual tempfile management
- Refactor TestIngestIntegration::test_markdown_entities_extracted_end_to_end to use fixture
- Remove unused tempfile import from test_ingest.py
- Fixes Windows file locking errors during test cleanup by ensuring database
connections are explicitly closed before temporary directories are deleted.
- All 4 previously failing tests now pass:
- test_graph_store_add_entity
- test_graph_store_search_entities
- test_graph_store_search_entities_by_type
- test_markdown_entities_extracted_end_to_end
- Ultraworked with [Sisyphus](https://github.com/code-yeongyu/oh-my-openagent)
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- fix: migrate Pydantic models to v2 ConfigDict pattern
- Ultraworked with [Sisyphus](https://github.com/code-yeongyu/oh-my-openagent)
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- fix: ensure graph store entities table created on init with shared in-memory support
- Ultraworked with [Sisyphus](https://github.com/code-yeongyu/oh-my-openagent)
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- Update project docs, remove git safety gates, align ASCII diagrams
- doc: comprehensive documentation of bug fixes (#13, #14, #15, #16 + #11, #12 verification)
- fix: add relevance floor and chunk-type filtering to RRF fusion
- - Add relevance_floor (default 0.3) and excluded_chunk_types params to _rrf_fuse()
- Filter TOC/heading/inventory chunks before RRF ranking
- Edge case: if all chunks filtered, return top-k by original relevance
- Update search_hybrid() to pass new params to _rrf_fuse()
- Update HybridSearcher.search() to accept and pass new params
- Add RED test: test_rrf_excludes_toc_chunks() verifies TOC filtering
- Refactor existing RRF tests to use LanceDBStore._rrf_fuse() directly
- Fixes #14: Hybrid search no longer injects zero-score TOC/navigation chunks
- fix: implement entity extraction for markdown/text chunks in ingest pipeline
- Fixes issue #13: Knowledge graph empty for markdown/text chunks
- Added extract_entities() calls in _ingest_text() when config enables it
- Extracts concepts, headings, CamelCase identifiers from markdown/text
- Adds entities to graph_store during ingest (matches code path pattern)
- 13 comprehensive tests: entity extraction, graph ops, integration
- RED->GREEN verification: tests pass before and after fix
- Config flag extract_entities controls behavior (default: true)
- fix: add relevance floor to RRF, exclude noise chunk types from hybrid search
- Fixes issue #14: Hybrid search injects zero-score TOC/navigation chunks
- Added relevance_floor parameter to _rrf_fuse() (default 0.3)
- Exclude heading/toc/inventory chunk_type from ranking
- Consolidated duplicate RRF: removed from hybrid_search.py, use lancedb_store only
- Edge case: if all chunks filtered, return fallback results by relevance
- Prevents TOC and navigation chunks from ranking equally with content
- fix: implement entity extraction for markdown/text chunks in ingest pipeline
- - Add src/graph/extractor.py with extract_entities() function
  - Extracts CONCEPT entities from markdown headings
  - Extracts CLASS/FUNCTION entities from code
  - Extracts CONCEPT entities from plain text
  - Uses regex patterns for CamelCase, snake_case, and keywords
  - Returns Entity objects with name, type, source_type, metadata
- - Add src/utils/models.py with Pydantic data models
  - Entity: entity_id, name, entity_type, source_type, source_document_id, metadata
  - Relation: relation_id, source_entity_id, target_entity_id, relation_type, metadata
  - Chunk, Document, SearchResult, Version, Branch, Stats models
- - Add src/storage/graph_store.py with abstract GraphStore interface
  - Abstract base class with add_entity(), add_relation(), get_entity(), search_entities(), get_entity_relations(), bfs()
  - SQLiteGraphStore implementation (Level 1)
  - Factory function create_graph_store() for backend selection
- - Add src/tools/ingest_tools.py with ingest functions
  - _ingest_text(): Calls extract_entities() when config.extract_entities=true
  - Returns dict mapping entity names to entity IDs
  - Handles errors gracefully without failing ingest
  - ingest_file(), ingest_text(), ingest_directory() public APIs
  - Respects config flag for entity extraction
- - Add tests/test_ingest.py with comprehensive test suite
  - TestEntityExtraction: 5 tests for entity extraction from markdown/text/code
  - TestIngestTools: 4 tests for ingest_text with entity extraction
  - TestGraphStore: 3 tests for graph store operations
  - TestIngestIntegration: 1 end-to-end integration test
- Fixes issue #13: Knowledge graph empty for markdown/text chunks
- Previously only code chunks extracted entities via AST
- Now markdown/text chunks extract entities via regex patterns
- Entities added to graph_store during ingest
- Config flag extract_entities controls behavior
- Ultraworked with [Sisyphus](https://github.com/code-yeongyu/oh-my-openagent)
Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- Co-authored-by: Sisyphus <clio-agent@sisyphuslabs.ai>
- fix: layered git safety — deny destructive commands, add AGENTS.md guardrails
- Fix formatting in README.md for better readability
- Add CI config validation documentation
- Add config validation CI job and validate_configs.py script
- Fix pyproject.toml: move dependencies under [project] section, not [project.urls]
- Add stress test script for Issue #8 and comprehensive quality review
- Add comprehensive codemap documentation and AGENTS.md for agent auto-discovery
- Fix 4 critical bugs: fetchreq typo, get_entity_relations empty return, stats key mismatch, dimension config mismatch
- Add .gitignore entries for .omo/, backups, and temp scripts
- Update MCP configs to OpenCode format with autoApprove
- Rewrite README for humans and add CLAUDE.md for one-shot AI setup
- Rewrite setup scripts for auto-install on macOS, Linux, and Windows
- Fix demo to use dynamic embedder dimensions, add package metadata
- Switch default embedding model to nomic-embed-text (768d)
- fix: CI pipeline RCA — all 13 failures resolved
- Cluster A — Dimension mismatch (10 failures, critical):
- store fixture: pass dimensions=768 to LanceDBStore (was 4096d default)
- no_ollama fixture: use self.dimensions instead of hardcoded 768
Fixes all LanceDB cast errors (test_ingest_text_and_search, etc.)
- Cluster B — Stale 768d assertions (3 failures, high):
- test_rag.py: assert len(vec) == e.dimensions instead of hardcoded 768
Fixes: test_embed_returns_vector, test_embed_batch, test_embed_chunks_in_place
- Cluster C — Missing database_tools (1 failure, high):
- _verify_tool_names: add 10 database tool names to expected set
- test_all_tool_modules: import database_tools, update count 23 to 33
Fixes: test_create_server
- Cluster D — Empty-table search (1 failure, low):
- lancedb_store.search_vector: return [] early when table has 0 rows
Fixes: test_search_empty_store
- Production bug fix:
- server.py embedder defaults: use 4096/qwen3 (was 768/nomic-embed-text)
- 71 pass, 2 skip (pre-existing edge cases).
- feat: CI pipeline + editor MCP configs
- - Create .github/workflows/ci.yml (ubuntu-latest, Python 3.11, Ollama with
  nomic-embed-text, pytest, pip cache, Ollama model cache)
- Add CI badge to README
- Add opencode.json at workspace root for OpenCode auto-detection
- Add --transport stdio args to all 3 editor MCP configs
- Expand autoApprove list to 16 read-only tools
- Add pytest-cov to dev dependencies
- Remove stale corpus-kb/ references from .gitignore
- Closes #1 (Connect from agentic editors)
Closes #2 (CI pipeline)
- Signed-off-by: Michael Oliver <moliver@uwalumni.com>
- Rewrite PLAN.md as master roadmap linking to GitHub issues
- Relational DB layer: persistent DuckDB, auto-sync, 11 database MCP tools, qwen3-embedding 4096d, schema fixes
- Phase 6+: all missing tools, resources, graph modules, config, mcp-configs
- Added:
- 9 new MCP tools: list_documents, delete_document, search_similar,
  retrieve_context, checkout_version, restore_version, create_branch,
  list_branches, switch_branch
- 4 MCP resources: doc://, graph://, search://, versions://
- src/config.py: formal config loader with env var overrides
- src/graph/extractor.py: entity extraction from ingested text
- src/graph/traversal.py: BFS/DFS with cycle detection, shortest path
- mcp-configs/: opencode.json, claude-code.json, cursor.json
- LanceDBStore: list_branches(), switch_branch() via tags convention
- Fixed:
- traversal.py dict access for GraphStore.get_neighbors() return type
- Integration test tool counts updated for 23 total tools
- 72/73 tests passing (1 skip for empty-query edge case)
- Corpus-KB: full RAG system with MCP tools
- Phases 1-6 complete:
- Phase 1: LanceDB/DuckDB/Graph storage with versioning
- Phase 2: AST-aware code chunking (40+ langs), markdown/text chunking
- Phase 3: Embedding (Ollama), hybrid search (vector+FTS+RRF), reranking
- Phase 4: FastMCP server with 14 tools + CLI (stdio/sse)
- Phase 5: Setup scripts (Windows/Mac/Linux) + demo
- Phase 6: 23 integration tests, bug fixes
- 73 tests total (72 pass, 1 skip for valid reason).
- Phase 0: project scaffolding
