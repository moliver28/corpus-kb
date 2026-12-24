# Admin Guide

This page is for operators: configuration, schema, maintenance, and troubleshooting.

## Contents

- [Configuration reference](#configuration-reference)
- [Database schema](#database-schema)
- [Multi-tenancy](#multi-tenancy)
- [DuckDB engine notes](#duckdb-engine-notes)
- [DuckDB backend: setup and doctor](#duckdb-backend-setup-and-doctor)
- [Backup and restore](#backup-and-restore)
- [Monitoring](#monitoring)
- [CI/CD pipeline](#cicd-pipeline)
- [Release path](#release-path)
- [Troubleshooting](#troubleshooting)
- [Next steps](#next-steps)

---

## Configuration reference

All tunable values live in `config.yaml` at the project root. Environment variables override some values in the file (see the table below). Every key listed here has a live consumer; dead keys are removed on sight.

### `server`

| Key | Default | Description |
|-----|---------|-------------|
| `host` | `localhost` | HTTP server host |
| `port` | `8010` | HTTP server port |

### `database`

| Key | Default | Description |
|-----|---------|-------------|
| `backend` | `postgres` | Storage engine: `postgres` or `duckdb`. The loader refuses Postgres-only engines while `duckdb` is set |
| `connection_string` | `postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb` | Postgres URL |

### `embedding`

| Key | Default | Description |
|-----|---------|-------------|
| `provider` | `ollama` | Embedding provider (`ollama` or `pgml`). pgml cannot serve a 4B embedder |
| `fallback_provider` | `ollama` | Provider used when the primary fails |
| `model` | `qwen3-embedding:4b` | Model name. Must emit exactly 2560 dimensions — see "Embedding dimensions and the vector schema" |
| `base_url` | `http://localhost:11434` | Ollama API URL |
| `batch_size` | `32` | Embeddings per batch |
| `max_batch_texts` | `32` | Hard cap on texts sent as one `input` array per embed API call. Bounds one request even when `batch_size` is set higher |
| `dimensions` | `2560` | Vector dimensions for the model. Must match the schema column for ingest to work |
| `mrl_trained` | `true` | Whether the model is Matryoshka-trained (gates the matryoshka arm and the dimensions passthrough) |
| `query_instruction` | `true` | Gates the query-side instruction prefix at `instruct()` |
| `late_chunking` | `true` | Late chunking for document ingest when the model supports it |

### `retrieval`

| Key | Default | Description |
|-----|---------|-------------|
| `mode` | `hybrid_rrf` | Only supported value today; other values are rejected at load time |
| `vector_candidates` | `150` | Live vector-arm depth before fusion. Effective limit is `max(candidates, k * 2)` |
| `lexical_candidates` | `150` | Live FTS-arm depth before fusion. Same floor rule |
| `rrf_k` | `60` | Reciprocal Rank Fusion constant |
| `expand_to_parent` | `true` | Post-fusion small-to-big parent expansion. Fail-open |
| `exclude_degraded` | `true` | Vector search skips rows flagged degraded |
| `exact_filter_selectivity_threshold` | `0.05` | Selectivity gate for exact-filter plans |
| `matryoshka_enabled` | `false` | Two-stage matryoshka retrieval (needs `embedding.mrl_trained`) |
| `matryoshka_dim` | `1024` | Front-slice width for the matryoshka arm |
| `candidate_multiplier` | `8` | Matryoshka candidate fan-out (candidates = k * multiplier) |
| `self_query.*` | (block) | Predicate parser sub-settings |
| `multi_query.enabled` | `false` | Multi-query rewriting (issue #136): rewrite the query into diverse rewrites and fuse all legs through the RRF fusion. Opt-in: expansion has limited benefit for precise numerical queries. A down rewriter means the single-query path plus a degraded note |
| `multi_query.variants` | `3` | Rewrite count (1-10). Fusion runs (variants + 1) x 2 ranked lists; latency is one LLM call plus one extra retrieval pass per rewrite |
| `multi_query.model` | `qwen3:4b` | Chat model for the rewriter |
| `multi_query.base_url` | `http://localhost:11434` | Ollama API URL for the rewriter |
| `multi_query.timeout_seconds` | `8` | Timeout for the rewriter call |
| `hnsw.*` | (block) | `m`/`ef_construction` (index DDL, mirrored by migration 025) plus the scan trio |

### `reranking`

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `false` | Opt-in score-based rerank stage (degrades honestly to the fused order) |
| `backend` | `null` | `null`/`generative` = qwen3 judgment scorer; `llamacpp` = true cross-encoder via llama-server; `fake` = test double |
| `model` | `qwen3-reranker:4b` | Rerank model. Not on the Ollama registry; use a pulled chat model or backend `llamacpp` |
| `llamacpp_url` | `http://localhost:8080` | `/v1/rerank` endpoint for backend `llamacpp` (llama-server default port) |
| `allow_remote_urls` | `false` | Opt-in for remote rerank endpoints; localhost and private hosts are always allowed |
| `over_retrieve_n` | `60` | Rerank pre-fetch width for the fused candidates |
| `candidates` | `100` | Cap on results entering the reranker |
| `return_top_k` | `20` | The default return k: search/query callers that omit k get this value |
| `max_pair_tokens` | `768` | Document-side truncation per scored pair |
| `score_floor` | `0.15` | Drop results below the calibrated score |
| `calibration` | `minmax` | Score post-processing (`minmax` or `none`) |

#### Real cross-encoder reranking via llama-server

Ollama 0.31.1 has no rerank endpoint. It also refuses reranker GGUFs on
the generate route, so it cannot produce true cross-encoder scores. The
standard path is a rank-capable llama.cpp server:

1. Download a rank-pooling GGUF (for example `Qwen3-Reranker-0.6B-Q8_0.gguf`).
2. Start the server: `llama-server -m Qwen3-Reranker-0.6B-Q8_0.gguf --port 8080 --reranking --pooling rank --embedding`.
3. Set `reranking.backend: llamacpp` in `config.yaml`, then restart corpus-kb.

The reranker then posts to `http://localhost:8080/v1/rerank` and returns
graded relevance scores. `corpus-kb doctor` probes the server under
"reranker backend". Without the server, the stage falls open to the fused
RRF order.

When the backend is `llamacpp`, `doctor` also runs a sanity pair against
`/v1/rerank`. The pair is one short query with two short texts: one on
topic, one not. `doctor` warns when the topic text does not outscore the
other text, or both scores sit near zero. A conversion that lost the
classifier tensor can pass `/health` and still return useless scores.

The llama.cpp switch is an opt-in overlay, not a shipped default. The shipped
defaults stay `enabled: false` and `backend: null`. Enable it one deployment
at a time: set the block in your `config.yaml`. A profile can flip
`reranking.enabled`, `reranking.over_retrieve_n`, and `reranking.score_floor`
for one corpus. A profile cannot set `backend`. Point `backend` at llama-server
in `config.yaml`, or through a `CORPUS_KB_CONFIG_OVERLAY` file. The global
default switch stays deferred.

Legacy namespaces: `search.*`, `ingest.hierarchy.*`, and `contextual.*`
still work as aliases. Canonical keys win; alias use logs a deprecation
warning.

### `topics`

The Wave 4 topic layer (`src/corpus_kb/topics/`, [ANALYSIS.md](ANALYSIS.md),
"Topics"). Ships dormant; the BERTopic import needs the `[topics]` extra.

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `false` | Feature flag. `topics-build` answers with an honest no-op while off |
| `method` | `bertopic` | Only `bertopic` exists; unknown values are rejected at load |
| `llm_reduction` | `true` | LLM labels (and merges) on top of the c-TF-IDF labels; failures keep the c-TF-IDF labels |
| `min_topic_size` | `auto` | `"auto"` = the BERTopic default (10, reported); or a positive int |
| `llm` | `qwen3:4b` | The reduction model |
| `llm_base_url` | `http://localhost:11434` | Ollama host for the reduction step |
| `fixture_dir` | `tests/fixtures/topics_recorded` | Recorded reduction answers (SHA256-keyed) |
| `live_fallback` | `false` | Allow live reduction calls when no fixture exists |

### `ui.spa`

The browser UI runtime keys (the SPA reads them from
/app/runtime-config.json at boot; see [UI.md](UI.md)). They tune the
running app without a rebuild.

| Key | Default | Description |
|-----|---------|-------------|
| `poll_ms` | `2000` | Milliseconds between status polls on the Scale page. Whole number, 100 to 60000 |
| `request_timeout_s` | `60` | Seconds one app API call waits before giving up. Number, 0.1 to 600 |
| `max_upload_mb` | `50` | Largest file the upload page accepts, in megabytes. Whole number, 1 to 2048 |

### `graph`

| Key | Default | Description |
|-----|---------|-------------|
| `backend` | `age` | Graph store backend (`age` or `postgres`) |
| `duckdb_graph_backend` | `cte` | DuckDB-only traversal engine: `cte` (recursive CTE) or `duckpgq` (opt-in DuckPGQ. Falls back to the CTE with one warning on failure or past 3 hops). See [STORAGE-BACKENDS.md](STORAGE-BACKENDS.md) |
| `max_hops` | `5` | Graph traversal depth cap. Positive int, 1 to 25; the ceiling matches the AGE cap |
| `extractor` | `ml` | LEGACY alias for `extraction.backend`. Accepted forever; `extraction.backend` wins when both are set |
| `extract_entities` | `true` | Enable entity extraction during ingest |
| `ontology_path` | `config/ontology.yaml` | Ontology vocabulary file |
| `fixture_dir` | `tests/fixtures/langextract_recorded` | Recorded fixtures for offline runs |
| `live_fallback` | `false` | Allow live LLM calls when no fixture exists |
| `model_version` | `langextract-default` | Extraction provenance tag stored on relations |
| `prompt_version` | `v1` | Extraction prompt provenance tag |

### `graph_policy`

Which extracted relations reach the graph store. The pipeline's extract
stage reads it; nothing else does.

| Key | Default | Description |
|-----|---------|-------------|
| `mode` | `all` | `all` writes every extracted relation. `semantic_only` keeps only the relation types the ontology marks `graph_eligible` and drops the rest, in stable input order |

### `extraction`

| Key | Default | Description |
|-----|---------|-------------|
| `backend` | `ml` | PREFERRED extraction-backend key: `ml`, `regex`, `langextract`, `pgml`, or `gliner` |
| `gliner.enabled` | `false` | Opt-in gate for the GLiNER2 backend |
| `gliner.model` | `fastino/gliner2-large-v1` | GLiNER2 model |
| `gliner.revision` | `d7aa8a2850d175a9227ff80358ea380723d03ad2` | Model revision (HF commit sha; issue #86 item 4) |
| `gliner.types` | `[person, organization, location, date, money, product]` | Mention-level types |

### `research`

Research-domain blocks (transcript ingestion, inductive engine, embedder
promotion guard). Determinism pins (UMAP seeds, scoring batch size) are CODE
CONSTANTS on purpose — only governance knobs live here.

#### `research` role engine

| Key | Default | Description |
|-----|---------|-------------|
| `org_domains` | `[]` | Internal org email domains, e.g. `["acme.com"]`. Matched speakers form the internal team; the highest `(question_ratio, talk_turns)` becomes moderator and low-talk peers become observers |
| `known_moderators` | `[]` | Optional email/name allowlist forced to moderator |
| `known_observers` | `[]` | Optional email/name allowlist forced to observer (not codable) |
| `consumer_domains` | `gmail.com`, `outlook.com`, ... | Free-mail domains; always external (participants) unless allowlisted |
| `fuzzy_threshold` | `82` | RapidFuzz token-set / Jaro-Winkler score floor linking speaker labels to invite CN names and email local parts |

#### `research.embedder`

| Key | Default | Description |
|-----|---------|-------------|
| `dimensions` | `1024` | Promotion guard: non-1024 winners HALT, never silent-pad |

The embedding strategy (G1 winner: naive-prefix) and the `"1024"` row
revision tag are fixed in code — deliberately not configuration.

#### `research.ingest`

| Key | Default | Description |
|-----|---------|-------------|
| `watch_interval_s` | `10` | `corpus-kb research ingest --watch` poll interval (seconds) |

#### `research.inductive`

| Key | Default | Description |
|-----|---------|-------------|
| `entropy_threshold` | `0.85` | Normalized soft-entropy gate for the LLM meta-decision |
| `recluster_every_batches` | `8` | Full re-cluster cadence (v5 §9.5: every 5-10 batches) |
| `centroid_drift_threshold` | `0.15` | Mean cosine drift between snapshots triggering early refresh |
| `tau_dup` | `0.85` | Promote-time duplicate gate (calibrated from gold when available). Statements claim ops use `statements.tau_dup` |

#### `statements`

| Key | Default | Description |
|-----|---------|-------------|
| `tau_dup` | `0.91` | Claim-identity cosine threshold for `statements_saturation` clustering and `statements_merge` Gate 1. Calibrated by the #636 gold-pair study. Separate from `research.inductive.tau_dup` |

### `installer`

| Key | Default | Description |
|-----|---------|-------------|
| `postgres_image` | `ghcr.io/moliver28/corpus-kb-postgres:0.1.0-pg17` | Postgres image for `corpus-kb setup` |
| `data_dir` | `~/.corpus-kb` | Installer checkpoint + data directory |
| `verify_image_signature` | `true` | Verify the Postgres image signature (cosign) before pull |
| `profiles.*` | (block) | Hardware profiles (minimal / balanced / performance) |

### `textbook`

The windowed large-PDF strategy ([INGESTION.md](INGESTION.md),
"The textbook strategy"). Unknown or malformed keys keep their defaults.

| Key | Default | Description |
|-----|---------|-------------|
| `min_pages` | `120` | The page-count gate: PDFs at or above this count take the windowed path. Shorter PDFs fall back to the default plan |
| `window_pages` | `50` | Pages per parse window; one Docling call per window |
| `parser` | `docling` | The page parser: `docling`, `paddle-vl`, or `pypdf`. `paddle-vl` is the PaddleOCR-VL challenger; it needs the `[ocr-vl]` extra and parses page text only today |
| `cache_dir` | `~/.corpus-kb/textbook-cache` | The parsed-window cache root, keyed by parser version, file SHA-256, and window index |
| `worker_reuse` | `true` | In child mode, keep one loaded parser worker alive across windows and documents. The model then loads once per worker, not once per window. `false` restores one child per window |
| `worker_max_windows` | `32` | Windows one parser worker serves before the parent stops it and spawns a fresh one. This recycles the worker, so no worker grows without bound |
| `worker_idle_ttl_s` | `600.0` | Seconds an idle parser worker stays alive. The parent checks this when the next window asks. An idle server then sheds its loaded parser children instead of holding them forever |
| `structured_output` | `false` | Keep rich page structure (heading level, page box, table markdown) in the parsed windows |
| `citations` | `false` | Write a plain-English `citation` string (true pages, section title) into each chunk's metadata |

The cache grows and nothing prunes it today. Each parsed window is one
JSON file named `<parser>-<16 hex chars>-w<NNNN>.json` under
`textbook.cache_dir`. A changed file or a parser change adds new files;
the old files stay. To reclaim the space, delete the directory. That is
safe at any time: the next run re-parses what it misses, so a delete
only costs parse time. This version ships no automatic cache pruning.

### `queue`

The durable ingest queue
([HARNESS-PLAYBOOKS.md](research/HARNESS-PLAYBOOKS.md), "Recipe: queue
the textbooks"). Enqueue lands rows; a worker drains them.

| Key | Default | Description |
|-----|---------|-------------|
| `autorun` | `false` | `true` lets the server start a queue worker at boot; `false` keeps the queue at rest until `corpus-kb queue-run` starts |
| `poll_seconds` | `20` | Seconds between the worker's claim scans. Positive int |
| `stale_lease_seconds` | `600` | How long a running row's heartbeat may go quiet before the worker may reclaim it. Positive int |
| `max_attempts` | `3` | Retry cap per row. Each failed run or reclaimed stale lease costs one attempt; the row lands on `failed` past the cap. Positive int |

### `analysis.routing`

The question router's decision knobs. The reader is
`src/corpus_kb/analysis/question_router.py`; the operation is
`analysis_route`. The router resolves a question when the top score
clears the threshold and beats the runner-up by the margin.

| Key | Default | Description |
|-----|---------|-------------|
| `confidence_threshold` | `0.55` | The top score must reach this value to resolve |
| `fallback_log_path` | `analysis_routing_fallbacks.jsonl` | JSONL audit file for unresolved routes. The default is a relative path: it resolves against the server process working directory. Use an absolute path for services |
| `llm_fallback_enabled` | `false` | Send ambiguous routes to the LLM handler. A fallback call inherits the LLM timeout (120 s default; `CORPUS_KB_LLM_TIMEOUT_S` tunes it) |
| `margin` | `0.10` | The top score must beat the runner-up score by this much |

This block is not the top-level `routing:` block. The top-level block
drives query routing in retrieval and carries its own
`confidence_threshold` (`0.35`). The two blocks never mix.

### `telemetry`

The opt-in, local event log (issue #442). Off by default: nothing is
written while `enabled` is `false`. When on, the analysis-op adapters
append one JSONL line per run to `events.jsonl` under `log_dir`. Events
carry method id, outcome class, duration, and session counters only —
no content, no queries, no network. `scripts/telemetry_report.py` reads
the folder, confirms the derived ladder, and flags order or concept
divergence for human review. The report never writes register rows,
rungs, or order.

| Key | Default | Description |
|-----|---------|-------------|
| `enabled` | `false` | Opt-in flag. Every code path runs green while it is `false` |
| `log_dir` | `telemetry_logs` | Folder for `events.jsonl`. A relative value resolves under `installer.data_dir` at load time, never against the working directory |

### Environment variables

Every `CORPUS_KB_*` variable the code reads. `corpus-kb doctor` warns when a set variable is NOT in this table. That variable is dead for this version: remove it, or set the config key instead.

| Variable | Overrides / feeds | Consumed by |
|----------|-------------------|-------------|
| `CORPUS_KB_CONFIG` | config discovery: absolute path to the config file | `config.load_config` |
| `CORPUS_KB_DATABASE_URL` | `database.connection_string` | `load_config`, `server_wiring`, `domain.application`, `_setup.migrate`, `_setup.install`, `_setup.validate_migration` |
| `CORPUS_KB_DATABASE_BACKEND` | `database.backend` | `load_config` |
| `CORPUS_KB_EMBEDDING_MODEL` | `embedding.model` | `load_config` |
| `CORPUS_KB_EMBEDDING_DIMENSIONS` | `embedding.dimensions` | `load_config`, `_setup.store_width` (migrate-time DDL and the boot guard, both engines) |
| `CORPUS_KB_OLLAMA_HOST` | `embedding.base_url` (the Ollama endpoint, for example `http://ollama:11434` in a compose network) | `load_config` |
| `CORPUS_KB_GRAPH_BACKEND` | `graph.backend` | `load_config` |
| `CORPUS_KB_HOST` | `server.host` (HTTP bind address; the compose entrypoint passes it to `corpus-kb start`) | `load_config`, `docker/app/entrypoint.sh` |
| `CORPUS_KB_PORT` | `server.port` | `load_config` |
| `CORPUS_KB_SOCKET_PATH` | `server.socket_path` (JSON-RPC socket file; POSIX) | `load_config` |
| `CORPUS_KB_CONFIG_OVERLAY` | (no config key; `os.pathsep`-split overlay YAML paths, deep-merged in order after the main file, before env overrides) | `config.load_config` |
| `CORPUS_KB_SUPERUSER_DSN` | (no config key; superuser DSN for `corpus-kb migrate --superuser-dsn` and `corpus-kb quickstart --superuser-dsn`) | `cli.cli_migrate`, `_setup.quickstart` |
| `CORPUS_KB_OPENAI_COMPAT` | `server.openai_compat` | `load_config` |
| `CORPUS_KB_OTLP_ENDPOINT` | `observability.otlp_endpoint` | `load_config` |
| `CORPUS_KB_LLM_TIMEOUT_S` | `llm.timeout_s` (seconds per chat/generate call, default 120) | `load_config`, `handlers.llm_handler` |
| `CORPUS_KB_INSTALL_DATA_DIR` | `installer.data_dir` | installer checkpoint state (`_setup.install_state`) |
| `CORPUS_KB_INSTALL_POSTGRES_IMAGE` | `installer.postgres_image` | `corpus-kb setup` image pull/verify (`_setup.install`) |
| `CORPUS_KB_INSTALL_VERIFY_IMAGE_SIGNATURE` | `installer.verify_image_signature` | `corpus-kb setup` image verify (`_setup.install`) |
| `CORPUS_KB_TELEMETRY_ENABLED` | `telemetry.enabled` | `load_config` (the opt-in local event log, issue #442) |
| `CORPUS_KB_SNAPSHOT_PERIOD` | (no config key; aggregate snapshot interval, default 100) | `domain.application` |
| `CORPUS_KB_TEST_DB` | (no config key; throwaway test DB name, default is per-process `corpus_kb_t11_<pid>_test`) | `tests/research_db.py` |
| `CORPUS_KB_TEXTBOOK_GOLDEN_DIR` | (no config key; overrides the golden-bench corpus directory, see `eval/golden_fetch.py`) | `eval/golden_fetch.py` |
| `CORPUS_KB_UI_OPEN` | (no config key; set to `0` to keep the server from opening a browser tab) | `server_wiring.browser_open_enabled` |

### Embedding dimensions and the vector schema

The vector column type is `halfvec(W)`, where W is the configured
embedding width. The migration DDL carries the width as a placeholder
(`__EMBEDDING_DIMS__`). Both migration runners substitute it from
`embedding.dimensions` before they apply a file. Each run records the
applied width in the store meta table. `CORPUS_KB_EMBEDDING_DIMENSIONS`
overrides the config key, so the env var drives the migrate-time DDL on
both engines.

The shipped store is built at W = 2560 for `qwen3-embedding:4b`. pgvector
enforces the exact width — verified on pgvector 0.8.x / Postgres 16:

| Model | Dimensions | Fits the shipped 2560 store? |
|-------|------------|------------------------------|
| `qwen3-embedding:4b` (shipped default) | 2560 | YES — matches the column |
| `nomic-embed-text` | 768 | NO. Set `embedding.dimensions` to 768 and migrate a fresh store first |
| `qwen3-embedding:8b-q8_0` | 4096 | NO. Set `embedding.dimensions` to 4096 and migrate a fresh store first |

halfvec is required at 2560: pgvector HNSW caps `vector` at 2000
dimensions and `halfvec` at 4000. The 2560-dim column carries a real HNSW
index (`halfvec_cosine_ops`, m = 16, `ef_construction` = 128). The doctor
warns when `retrieval.hnsw.m`/`ef_construction` drift from the live index
options.

Vectors are never padded and never truncated. Five guards make this honest:

1. **At migrate**: the runner substitutes the configured width into the DDL on both engines and records the applied width.
2. **At boot**: the store-width boot guard compares the configured width with the recorded width. A mismatch raises one typed message, the same on both engines.
3. **At ingest**: the write path probes the column width first. A mismatch raises a typed `config_error`.
4. **At the embedder**: the first embed response is width-checked. A wrong-width model raises a `config_error` with the native-width fix.
5. **In doctor**: the dimension check compares the config with the column type. It reports the stored per-row histogram. FAIL on mismatch.

The fix for a width mismatch has two shapes. Set `embedding.dimensions`
back to the recorded store width. Or re-migrate the store with the new
width.

A width change retypes the column, so stored embeddings for the old
width become stale (`embedding IS NULL`). `corpus-kb
ingest-reembed` rebuilds stale rows, not only degraded-flagged rows.

---

## Database schema

The Postgres schema has 12 projection tables plus supporting tables for eventsourcing, tags, metadata, idempotency, and RLS.

```mermaid
erDiagram
    tenants ||--o{ documents : has
    documents ||--o{ chunks : contains
    chunks ||--|| chunks_vectors : embeds
    documents ||--o{ entities : extracted
    entities ||--o{ relations : connects
    documents ||--o{ document_tags : tagged
    tags ||--o{ document_tags : used
    documents ||--o{ metadata : stores
```

### Migrations

Schema changes are managed through idempotent SQL migrations in `src/corpus_kb/migrations/`. The migration runner (`src/corpus_kb/_setup/migrate.py`) tracks applied migrations in `corpus.schema_migrations` and runs each unapplied file inside a transaction.

```bash
# Run migrations. Native-Postgres path (port 5432). The bundled compose
# stack publishes 5433 instead — see OPERATIONS.md, "Ports".
export CORPUS_KB_DATABASE_URL=postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb
corpus-kb migrate

# List what would run, apply nothing
corpus-kb migrate --dry-run

# Machine-readable report
corpus-kb migrate --json
```

`python src/corpus_kb/_setup/migrate.py` still works (it reads `CORPUS_KB_DATABASE_URL`). The installer (`corpus-kb setup`, compose path) runs migrations for you.

Re-running is safe — already-applied migrations are skipped.

`migrate` applies only the numbered migrations. They build on the base schema
from `storage/schema.sql`. On an empty database it stops with a message and
writes nothing. Run `corpus-kb quickstart` or `corpus-kb setup` first. Both
apply the base schema.

On the DuckDB backend the same runner applies `src/corpus_kb/migrations_duckdb/`. It tracks them in the database file's own `schema_migrations` table. `corpus-kb setup --backend duckdb` runs it for you.

#### Migrate flags for large or locked-down studies

```bash
# Session settings for heavy migrations (migration 015's dedupe is
# quadratic on large studies; 0.6.0 needed work_mem=1GB)
corpus-kb migrate --work-mem 1GB --maintenance-work-mem 1GB

# Run privileged steps as a superuser, then hand ownership and grants
# to the app role (the user in the configured DSN)
corpus-kb migrate --superuser-dsn postgresql://postgres:...@localhost:5432/corpus_kb

# Accept that migration 025 discards embeddings stored in the old
# vector column (the model changed; re-embed after the run)
corpus-kb migrate --reset-embeddings
```

`--superuser-dsn` also reads `CORPUS_KB_SUPERUSER_DSN`. Without it, migrations run as the configured role.

### Projection tables

| Table | Purpose |
|-------|---------|
| `tenants` | Multi-tenant placeholder; default tenant only today |
| `documents` | Document metadata: source, type, chunk count, hash |
| `chunks` | Text chunks with provenance and full-text index |
| `chunks_vectors` | pgvector embeddings for each chunk |
| `entities` | Knowledge graph nodes |
| `relations` | Knowledge graph edges |
| `tags` | Colored labels |
| `document_tags` | Many-to-many mapping |
| `metadata` | Key-value store per document or tenant |
| `projection_checkpoints` | Catch-up subscription state |
| `projection_dlq` | Failed projection events |
| `idempotency_keys` | Command deduplication |

The eventsourcing library owns `event_store` and `snapshot_store` automatically.

### Row-level security

Every table enables RLS and has a policy that checks `current_setting('app.current_tenant_id', true)::UUID`. Handlers set this with `set_config(..., is_local=true)` inside the same transaction (see `src/corpus_kb/storage/tenant_conn.py`). The default tenant UUID is `00000000-0000-0000-0000-000000000001`; direct SQL must set it the same way — see [OPERATIONS.md](OPERATIONS.md), "Tenancy".

---

## Multi-tenancy

Today Corpus-KB is single-tenant with the infrastructure already in place:

- All tables carry `tenant_id`.
- RLS policies enforce tenant isolation.
- Handlers pass `tenant_id` from the request into `SET LOCAL app.current_tenant_id`.

To add real multi-tenancy, create tenants in the `tenants` table and route each request to the right tenant context. Vector search is also tenant-isolated through `chunks_vectors.tenant_id`.

---

## DuckDB engine notes

DuckDB is the opt-in local engine (`database.backend: duckdb`). While an
ingest runs, a few read-time behaviors differ from Postgres. All of them
settle when the ingest commit lands. Engine selection, runtime tuning, and
the full swap guide live in [STORAGE-BACKENDS.md](STORAGE-BACKENDS.md).

- Chunk vectors and relations write in a second pass. A read during an
  ingest can see live chunks with no vectors yet, or relations that are
  one event behind. One transaction cannot span both write passes.
- A shrunken document updates its surviving chunks and tombstones the
  rest. The tombstones become visible at the commit, not one by one.
- A pipeline-carried document date lands on the first insert only. A
  changed date on a re-ingest updates Postgres; DuckDB keeps the first.
- `documents.chunk_count` stays 0 in the DuckDB table (one insert, no
  later update). Document reads compute the real count from `chunks`.

## DuckDB backend: setup and doctor

`database.backend: duckdb` selects the local one-file engine. The
one-command path needs no Docker:

```bash
corpus-kb setup --backend duckdb                        # default file: ./corpus.duckdb
corpus-kb setup --backend duckdb --dsn C:/data/kb.duckdb   # bare path or duckdb:/// DSN
corpus-kb setup --backend duckdb --dry-run              # preview the steps
```

The run:

- Installs the `duckdb` extra when it is missing.
- Applies `migrations_duckdb` (tracked in the file's own
  `schema_migrations` table).
- Creates the SQLite event store beside the file (`<file>.events.db`).
- Pre-installs the `fts` extension.
- Writes the config pair (`database.backend` +
  `database.connection_string`) into `config.yaml`.

One confirmation covers the run. Re-running is safe.

`corpus-kb doctor` prints a `Storage backend` section. On `duckdb` it
reports:

- **DuckDB file lock** — one process at a time may open the file. A FAIL
  names the likely holder: a running server or another DuckDB program.
- **FTS index watermark** — compares `chunks` rows with the lexical
  index rows. A stale or missing index rebuilds at the next search.
- **duckdb extension fts / vss / postgres** — `LOAD` probes on a scratch
  connection. A failure prints the offline vendoring fix
  (`extension_directory` plus a one-time `INSTALL` on an online
  machine). Auto-install stays off.
- **SQLite event store** — the sidecar opens, holds the library schema,
  and its event count is readable. A FAIL names the config hazard where
  the configured path IS the sidecar file.
- **engine fit** — the engine in use, plus a size suggestion.
  Exact-scan search suits roughly 100k chunks. Postgres with HNSW
  suits more. A suggestion, never a warning.

On `postgres` the section prints the engine line and the same size
suggestion. `CORPUS_KB_DATABASE_BACKEND` overrides `database.backend`
for the doctor probe, matching the runtime.

### Swap engines with migrate-data

`corpus-kb migrate-data` copies the corpus between Postgres and DuckDB.
It is CLI-only: the swap runs while the stack is down, because the
DuckDB file allows one writer. The command copies every table in
foreign-key order plus the event store, verifies per-table counts, and
checks a SHA-256 digest. The Postgres role needs `BYPASSRLS` (or
superuser); row-level security would filter the copy. See
[STORAGE-BACKENDS.md](STORAGE-BACKENDS.md), "Move a corpus with
`migrate-data`".

---

## Backup and restore

Back up the engine you run.

Postgres: use standard tools.

```bash
# Backup everything (schema + data). Port 5432 = native Postgres;
# the compose stack publishes 5433 (see OPERATIONS.md, "Ports").
pg_dump -d postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb \
  -F c -f corpus_kb_backup.dump

# Restore into a fresh database
pg_restore -d postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb_new \
  corpus_kb_backup.dump
```

The event store is included in the backup, so you can replay projections on restore.

DuckDB: stop the server, then copy the `.duckdb` file and the
`<file>.events.db` sidecar together. A clean shutdown has folded the
write-ahead log into the file. See [STORAGE-BACKENDS.md](STORAGE-BACKENDS.md).

---

## Monitoring

- Check `projection_dlq` for failed projection events.
- Check `projection_checkpoints` to see how far each projection has caught up.
- Use `GET /api/stats` or the MCP `get_stats` tool for counts.
- Watch the server logs for embedding failures, which degrade gracefully but leave zero vectors.

---

## CI/CD pipeline

The CI workflow runs on every pull request and push to `master`:

1. **lint (ruff)** — style checks plus dead-code, dependency, complexity, and layering gates
2. **type-check (pyright)** — static type checking
3. **validate-configs** — validates the MCP config files and the packaged defaults
4. **test** — runs the full pytest suite on Ubuntu, Windows, and macOS

A docs-quality workflow runs Vale on README and the top-level docs when they change. Other workflows check branch naming, commit messages, and the validation gate.

See `.github/workflows/` for the exact definitions.

---

## Release path

A release needs one manual procedure. You run five steps. The chain after the tag push is automatic.

1. Bump the version on develop. Branch `chore/release-<x>-<y>-<z>` off develop. Change two lines in one commit: `version` in `pyproject.toml`, and the root `version` line in `uv.lock`. Commit title: `chore: release X.Y.Z`. Open a PR to develop. Merge when CI is green.
2. Merge develop into master. Open the PR with base `master`, head `develop`. Title it `chore: release X.Y.Z`. Full CI runs on this PR. Merge when green.
3. Create the tag on master. `git tag vX.Y.Z <master-sha> && git push origin vX.Y.Z`. The version must equal the `pyproject.toml` version.
4. Merge the changelog bot PR. `changelog.yml` opens it into master. It runs checks natively (the release token creates it). Merge when green.
5. Verify. The version shows on PyPI (TestPyPI for an `rc`). The docker image `X.Y.Z-pg17` exists.

The chain behind step 3:

```
tag push
   -> tag-release.yml: guards + GitHub Release
   -> release.yml: prerelease to TestPyPI, final to PyPI
   -> changelog.yml: bot PR -> master
```

Rules that keep the chain alive:

- Do the merge first. The tag push runs the workflow copy stored on the tagged commit. Until develop merges, master lacks `tag-release.yml`, and a tag push does nothing. No run appears, and no error appears.
- A version with an `rc`, `a`, `b`, or `dev` part publishes to TestPyPI. A final version publishes to PyPI. Final publishes are permanent. A wrong one can only be yanked on pypi.org (owner UI).
- `release.yml` and `changelog.yml` run the copies on the default branch (develop). An edit to them takes effect only after it lands on develop. `tag-release.yml` runs the copy at the tagged commit.
- Nothing else carries the version. `openapi.py` reads it from the package. Do not edit version pins anywhere else.

Manual drill: `tag-release.yml` also runs by hand. A manual run prints the release command. It creates nothing unless you set `dry_run` to false.

One-time setups, both done on 2026-11-24:

1. The `RELEASE_PAT` secret exists. Releases made with the workflow token do not start the downstream workflows. If the token expires, a release fails loudly at the creation step. Store a new token with `gh secret set RELEASE_PAT --repo moliver28/corpus-kb`. The token needs `contents: write`, `pull-requests: write`, and `issues: write` on this repository. Without the pull-request scope, `changelog.yml` pushes its branch but cannot open the PR (issue #766).
2. The TestPyPI publisher for `publish.yml` is registered on the project. Issue #570 documents the proof.

Failure signatures (symptom -> cause -> fix):

| Symptom | Cause | Fix |
|---|---|---|
| Tag pushed, no workflow runs at all | Tag landed before the develop->master merge | Delete the tag (`gh api -X DELETE repos/moliver28/corpus-kb/git/refs/tags/vX.Y.Z`). Do the merge. Create the tag again. |
| `invalid-publisher` or `invalid-pending-publisher` in release.yml | The index-side trusted publisher is missing | Owner-only web fix: add the trusted publisher on pypi.org or test.pypi.org (Account -> Publishing). Fields: project, owner, repo, workflow name, environment. Then re-run failed jobs. |
| Every PR workflow shows `startup_failure` | Repo Actions setting flipped to local-only | `gh api -X PUT repos/moliver28/corpus-kb/actions/permissions -F enabled=true -F allowed_actions=all` |
| Publish run red with `400 File already exists` | Re-publish of an existing version | Harmless. Do not fix. |
| Two old red runs: Publish (2026-11-24) and Tag release negative path | Permanent proof artifacts | Never re-run or "fix" them. |
| tag-release.yml opened an issue on the tag push | A guard failed (version mismatch, tag not on master, release exists) | Follow the issue. The release-exists guard exits clean on purpose. |
| Bot PR has no checks | The PR predates the token fix, or came from the issue fallback | Close + reopen once, then merge. |
| Bot PR step fails on the token grant | RELEASE_PAT lacks the pull-request permission | Owner updates the token grant, then re-runs failed jobs. |

A final version publishes to PyPI.

---

## Troubleshooting

### Server fails to start with `No database connection string`

Set `CORPUS_KB_DATABASE_URL` or add `database.connection_string` to `config.yaml`.

### `relation "documents" does not exist`

Run migrations (`python src/corpus_kb/_setup/migrate.py`) or load the schema SQL manually (`psql -f src/corpus_kb/migrations/001_corpus_schema.sql`).

### Vector search returns empty results

- Verify Ollama is running and the model is pulled.
- Check that `chunks_vectors` rows exist and have non-null `embedding` values. Stale rows (`embedding IS NULL`) rebuild via `corpus-kb ingest-reembed`.
- Verify `embedding.dimensions` matches the embedding column size.

### Projections fall behind

Check `projection_checkpoints` and `projection_dlq`. Restart the server to resume catch-up subscriptions.

### RLS seems to return no rows

Confirm the tenant context is set. Querying directly with `psql` without setting `app.current_tenant_id` will return no rows.

---

## Next steps

- [Install guide](INSTALL.md)
- [Features overview](FEATURES.md)
- [API reference](API.md)
- [Development guide](DEVELOPMENT.md)
- [FAQ](FAQ.md)
