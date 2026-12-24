# Features

Corpus-KB turns your local files into a searchable, queryable corpus. This page explains what you can do once the server is running.

## Contents

- [Ingest anything](#ingest-anything)
- [Hybrid search](#hybrid-search)
- [Knowledge graph](#knowledge-graph)
- [Tags and metadata](#tags-and-metadata)
- [Versioning and replay](#versioning-and-replay)
- [Configurable embeddings](#configurable-embeddings)
- [LlamaIndex RAG backend](#llamaindex-rag-backend)
- [Sample knowledge and notebooks](#sample-knowledge-and-notebooks)
- [Multi-tenancy ready](#multi-tenancy-ready)
- [Research and coding subsystem](#research-and-coding-subsystem)
- [MCP tool reference](#mcp-tool-reference)
- [Next steps](#next-steps)

---

## Ingest anything

Send files, directories, or raw text into the pipeline. Corpus-KB detects the type automatically and chooses the right chunking strategy.

| Input | How it is handled |
|-------|-------------------|
| File | Detected by extension: code, markdown, plain text, or PPTX decks (slide-level structure + metadata) |
| Directory | Recursively ingests every supported file |
| Raw text | Optional type hint: code, markdown, or text |
| Website | `corpus-kb ingest-url URL` — robots-respecting fetch (optional same-domain crawl), heading-section chunks with OG/JSON-LD metadata |

Detection and chunking run through a pluggable **ingestion strategy**. The built-in `default` strategy preserves the classic behavior; built-in `transcript`, `pptx_structure`, and `web_structure` strategies give interviews, slide decks, and web pages first-class structure-aware chunking. Map source types to strategies in `config.yaml`, register one in-process, or ship one as an entry-point plugin — see [Ingestion strategies](INGESTION.md#ingestion-strategies).

**Website ingestion scope:** fetching is static-HTML (no JavaScript rendering) and robots-respecting. Private addresses are blocked by default; `web.allow_private_addresses` opts out for genuinely local targets. The fetcher size-caps the stream and crawls same-site only (hostname modulo `www`). JS-heavy single-page apps yield their shell content only.

### Code chunking

Code files are split using tree-sitter. Chunks respect AST boundaries: functions, classes, and methods stay intact. The grammars cover Python, JavaScript (with JSX), TypeScript (with TSX), Rust, Go, and Java. Other languages fall back to the default strategy. The full suffix table lives in the [FAQ](FAQ.md#what-languages-does-tree-sitter-support).

### Markdown chunking

Markdown is split at headings. Each section becomes a chunk with its heading path preserved, so search results know which section they came from.

### Text chunking

Plain text is split by semantic gaps. The chunker looks for topic shifts rather than cutting at fixed sizes, though the `ingest.chunking.*` caps (`chunk_tokens`, `overlap_tokens`) still apply.

### Pipeline stages

The ingest pipeline runs five stages:

1. **Partition** — break the file into semantic elements.
2. **Chunk** — group elements into coherent chunks.
3. **Embed** — send each chunk to the configured embedding provider (Ollama or PostgresML) and store the vector in Postgres via pgvector.
4. **Extract** — run the ontology-aware extractor to find entities and relations.
5. **Store** — persist chunks, vectors, entities, and relations directly to Postgres. The event store records what happened for audit and replay.

If the embedding provider is unavailable, embedding falls back to zero vectors. The affected chunks are flagged degraded in Postgres. Search leaves them out of vector results by default (`retrieval.exclude_degraded: true`) while reporting the exclusion in the response. `corpus-kb ingest-reembed` repairs them once the provider is back.

---

## Hybrid search

Search combines two signals and merges them with Reciprocal Rank Fusion.

```mermaid
flowchart LR
    Q[Query] --> VE[Vector Embedding]
    Q --> FTS[Full-Text Search]
    VE --> VEC[pgvector cosine distance]
    FTS --> PG[Postgres to_tsvector]
    VEC --> RRF[Reciprocal Rank Fusion]
    PG --> RRF
    RRF --> Results[Ranked Results]
```

- **Vector search** finds chunks that are semantically similar, even when the wording differs.
- **Full-text search** finds exact and near-exact keyword matches using Postgres `to_tsvector`.
- **RRF fusion** merges the two ranked lists into a single result list without needing calibrated scores.

Degraded (zero-vector) chunks are excluded from the vector arm while `retrieval.exclude_degraded` is `true` (the default). The response's `degraded_excluded` field says exactly what was left out.

You can filter by source type (`code`, `markdown`, `text`) and request surrounding context chunks.

### Search quality controls

Four stages tune recall and precision. Each stage fails open: retrieval keeps working without it.

- **Parent expansion** (`retrieval.expand_to_parent`, default on): after fusion, each hit can pull in its parent chunk for context.
- **Self-query filters** (`retrieval.self_query.*`): a local LLM parses filters out of the question. Every predicate is validated against a fixed whitelist and bound as a parameter. No LLM text reaches the SQL.
- **RRF fusion** (`corpus.rrf_fusion`): deterministic rank merging; tied scores keep a stable order.
- **Reranking** (`reranking.*`, off by default): a local judgment scorer reorders the fused results. Set `reranking.enabled: true` and `reranking.backend: llamacpp` for true cross-encoder scores from a llama.cpp reranker server. A reranker failure falls back to the fused order.

### Answer routing and verification

- **Adaptive routing** (`routing.*`): each question is matched to an intent prototype. Semantic questions run hybrid search, relational questions run SQL aggregates, and graph questions run entity traversal. Low confidence falls back to hybrid search.
- **Answer verification** (`judge.*`): each answer is split into assertions and scored against the cited chunks. The result is a groundedness score with `entailed` / `contradicted` / `unsupported` verdicts. The verifier abstains rather than guessing.

### Contextual retrieval

`ingest.contextualize.*` generates a short blurb per chunk that states where the chunk sits in its document. The blurb joins the embedding input and the full-text index. Missing LLM fixtures degrade to an empty blurb, so CI stays deterministic.

---

## Knowledge graph

Entities and relations are first-class citizens. The extractor recognizes things like classes, functions, concepts, people, organizations, and products. It links them with typed relations such as `PART_OF`, `MENTIONS`, `DEFINED_AS`, and `RELATED_TO`.

### Ontology-aware extraction

Entity and relation types are defined in `config/ontology.yaml`. The extractor validates every extracted entity and relation against this vocabulary, rejecting types that don't match. This prevents noise from inconsistent typing.

Five extraction backends ship. The default is `ml`, the composite engine:

| Backend | Config value | Description |
|---------|-------------|-------------|
| ML composite | `ml` (default) | Mode-gated composite. `zero_shot` mode (default) runs GLiNER2 entities plus GLiNER-Relex relations, both ontology-conditioned. `few_shot` and `customized` modes run LangExtract. |
| Regex | `regex` | Zero-dependency fallback. Fast, deterministic, no LLM calls. |
| LangExtract | `langextract` | LLM-based extraction with recorded fixtures for deterministic CI. |
| PostgresML | `pgml` | In-database ONNX NER with regex fallback. Requires `pgml` extension. |
| GLiNER | `gliner` | Opt-in mention-level NER (`fastino/gliner2-large-v1`); entities only, no relations. Needs the `ml` extra and `extraction.gliner.enabled: true`. |

You can:

- Search entities by name or type.
- Add entities and relations manually through the API or MCP tools.
- Traverse the graph with BFS from any starting entity.
- Query relations through Apache AGE Cypher if you enable the AGE extension.

---

## Tags and metadata

Organize documents without moving files.

- **Tags** are colored labels you can apply to any document.
- **Metadata** is a key-value store scoped to a document or global to the tenant.

Both are tenant-isolated through RLS and queryable through SQL.

---

## Versioning and replay

Corpus-KB uses event sourcing. Every ingest, update, and delete appends an immutable event to the event store. Projections read those events and build the Postgres tables.

This gives you:

- A complete audit trail.
- The ability to replay projections from any point in time.
- Tagged checkpoints for important moments.

The event store is the source of truth; the Postgres tables are read models that can be rebuilt.

---

## Configurable embeddings

Switch embedding providers and models by changing `config.yaml`:

```yaml
embedding:
  provider: ollama  # "ollama" | "pgml"
  model: qwen3-embedding:4b
  dimensions: 2560
  batch_size: 32
```

To use PostgresML for in-database embeddings (requires the `pgml` extension):

```yaml
embedding:
  provider: pgml
  model: intfloat/e5-small-v2
  dimensions: 384
```

The `dimensions` value must match the model output exactly. pgvector enforces the width with no padding and no truncation. The shipped schema stores `halfvec(2560)`; any other width needs a column migration first (migration 025 is the current regime).

### Late chunking (document pipeline)

`embedding.late_chunking: true` (the default) requests **late chunking**. The document is tokenized and run through the model once. Each chunk's vector is mean-pooled from the token states of its exact span. So every chunk vector has seen the whole document (better pronoun/coreference handling, no context bleeding at chunk boundaries). Documents longer than the model context are processed in sliding windows.

Activation is capability-checked and honest — late chunking runs only when all of:

- the `latechunk` extra and the model weights are installed. `corpus-kb models pull latechunk` installs both: the pip extra and the HuggingFace twin of the configured model,
- `embedding.model` is a token-level family (`qwen3-embedding*` — Ollama's endpoint serves pooled vectors only, so token states come from the local HF stack),
- `embedding.dimensions` matches the model's output width. The gate runs BEFORE the weights download, so a width mismatch costs nothing.

The late-chunk model IS `embedding.model` (one source of truth). The shipped `qwen3-embedding:4b` resolves to the HF repo `Qwen/Qwen3-Embedding-4B`: 2560 dims, 4096-token windows, 512-token stride. Window plans scale per model. A 16k-token window only fits the 0.6B model on an 8-16GB machine. The plans: 0.6B takes 16k/2k, 4B takes 4k/0.5k, 8B takes 2k/0.25k. `corpus-kb models list` shows the RAM and disk cost per model. Pooling runs on the tensor, on the chosen device. The device order is CUDA, then MPS on Apple silicon, then CPU. Each chunk pays one small copy after its span mean.

The SQL embed cache namespaces entries per mode. A cached vector from pooled runs never serves a late-chunking config, and the reverse holds too. An unchanged document re-ingests from cache and skips the forwards.

Otherwise the run uses pooled embeddings and the ingest result says so. `embedding_mode` records `"late-chunking"` or `"pooled"` (shown on the CLI as `embedding:`). `embedding_note` names the exact condition that fell back. Some chunk vectors cannot be located in the document text, or lack source spans. Those vectors pool individually rather than silently pool an unrelated region.

Ingest receipts can state the run's token spend. The `token_usage` key appears only when a backend reports its spend. Today that is the Ollama embedder: its embed responses carry a prompt token count. The section reads `{"embed": {"provider", "embedded_texts", "cached_texts", "prompt_tokens"}}`. `embedded_texts` counts texts sent to the provider; `cached_texts` counts texts served from the embedder cache. `prompt_tokens` appears only when the provider reported a total for every call it made. pgml embeddings run inside the database and report nothing; late-chunking runs on the local stack and reports nothing. Those runs carry no `token_usage` key. The key never invents a zero.

---

## LlamaIndex RAG backend

In addition to the built-in PostgresGraphStore search path, Corpus-KB includes an optional LlamaIndex RAG backend. The backend uses PGVectorStore for vector storage and Ollama for local embeddings.

The backend rides the optional `[llamaindex]` extra. Install it with `pip install 'corpus-kb[llamaindex]'`. Without the extra, the server boots with the mirror off and logs one line. Direct use raises `LlamaIndexDependencyError` with that install command.

```mermaid
flowchart LR
    Ingest --> GraphStore[PostgresGraphStore<br/>chunks + entities + relations]
    Ingest --> LlamaIndex[LlamaIndexPostgresBackend<br/>PGVectorStore + Ollama]
    Query --> GraphStore
    Query --> LlamaIndex
```

Key features:

- **PGVectorStore** for HNSW-indexed vector search in Postgres.
- **Ollama embeddings** — never falls back to OpenAI or cloud providers.
- **Dimension mismatch detection** — raises `DimensionMismatchError` if configured dimensions don't match the store.
- **RagBackend protocol** — `src/corpus_kb/storage/rag_backend.py` defines a `Protocol` interface so future backends can be added without changing callers.
- **Additive** — the LlamaIndex backend runs alongside the existing PostgresGraphStore path, not replacing it.

The backend is defined in `src/corpus_kb/storage/llamaindex_backend.py` and implements the `RagBackend` protocol from `src/corpus_kb/storage/rag_backend.py`.

---

## Sample knowledge and notebooks

Two built-in helpers shorten the first ten minutes.

**Sample knowledge**: `docs/demo-kb/` holds five short markdown files (a
welcome, an FAQ, architecture notes, a meeting record, and a glossary).
One click on the **Add** page (**Load sample knowledge**) or one command
(`corpus-kb demo-kb`) ingests them through the standard pipeline. The
receipt lists every file and its chunk count. The folder ships with the
repository; installed wheels report its absence with a fix.

**Notebooks console**: this is the research-notes console — the place to
ask questions over your coded corpus and read cited notes. The name is a
compatibility keepsake; the paths and tool names stay as shipped. With
the `[notebook]` extra, the running server serves marimo notebooks at
`/notebooks`. Three examples ship:
topic exploration, a retrieval ablation (FTS vs vector vs RRF ranks),
and an evaluation-report chart. The console is lazy: no extra or no
folder logs one line, and the server runs on. See
[NOTEBOOKS.md](NOTEBOOKS.md).

---

## Multi-tenancy ready

Every table has row-level security policies keyed to `app.current_tenant_id`. The default tenant is `00000000-0000-0000-0000-000000000001`. To add real multi-tenancy later, issue tenant-scoped tokens and set the tenant context per request.

---

## Research and coding subsystem

Corpus-KB runs qualitative coding studies end to end. The subsystem covers transcript ingestion, codebook governance, coding runs, human review, reporting, and a gated release lifecycle.

- **Transcripts**: `research ingest-transcript` parses speaker turns into questions and answers. `research ingest` takes files, directories, or globs with hash dedup and a `--watch` drop folder.
- **Codebooks**: `coding inductive` proposes codes from clusters. `codebook promote` mints a new version, and promotion is always a human decision.
- **Coding runs**: `coding run` scores units against a codebook version with calibrated thresholds. Gray or ambiguous assignments route to review.
- **Review**: `review accept` and `review override` record one human decision per assignment.
- **Reporting**: `research report` emits the governance report: exhaustiveness, cluster stability, overlap, inter-rater reliability, and the G3 audit.
- **The cycle**: `research cycle` chains the pipeline with halt gates at every human-critical step. `research demo` narrates the same pipeline on a bundled demo corpus.
- **Releases**: `release assess/request/review/release/status/compare` walk a codebook version from draft to a released codebook with gate evidence and named approvers.

Start with the [getting-started walkthrough](GETTING-STARTED.md); the full command reference is [research/README.md](research/README.md).

---

## MCP tool reference

The MCP stdio server ships with the package: `corpus-kb --transport stdio`
serves the tools below over stdin/stdout (`src/corpus_kb/mcp_server.py`). The tool
list is GENERATED from the same registry the CLI and HTTP surfaces use.
That registry is the parity catalogue (`src/corpus_kb/contracts/`) plus
the research/coding rows in `src/corpus_kb/registry/surfaces.py`. A new
catalogue row gains an MCP tool automatically. The parity gate
(`tests/test_surface_parity_deep.py`) holds every surface to the same
envelope.

Honest caveats:

- The `autoApprove` lists in `mcp-configs/*.json` and `opencode.json`
  name live tools only. A lockstep gate (`poe toolname-lockstep`) pins
  the lists to the tool catalogue in both directions. Unknown names in
  a client's own config are harmless: they never match.
- The table below lists the core tools. `corpus-kb operations --indent 0`
  prints the full live inventory with parameters and envelope keys.

| Surface | Tool | Description |
|---|---|---|
| Ingest | `ingest_text` | Ingest raw text with a source label and a document type |
| Ingest | `ingest_file` | Ingest one file; the document type is auto-detected |
| Ingest | `ingest_directory` | Ingest the supported files under one directory in one walk |
| Ingest | `ingest_url` | Fetch (or crawl) a website and ingest its HTML pages |
| Ingest | `ingest_status` | Recent runs from the `ingest_runs` ledger |
| Ingest | `ingest_reembed` | Re-embed degraded (zero-vector) chunks |
| Documents | `list_documents` | List ingested documents |
| Documents | `delete_document` | Delete one document by ID |
| Chunks | `signals_for_chunk` | Stored per-chunk signals: code, signal kind, score, detail |
| Graph | `add_entity` | Add one entity to the knowledge graph |
| Graph | `add_relation` | Add one relation between two entities |
| Search | `search` | Hybrid vector + full-text search |
| Search | `query` | Route one question to the vector, SQL, or graph backend |
| Search | `verify_answer` | Check each assertion of an answer against the cited chunks |
| Search | `ask` | Cited answer generated from retrieved evidence |
| Research | `research_ingest_transcript` | Ingest one transcript: turns, roles, exchanges |
| Research | `research_ingest` | Dynamic ingest of file/dir/glob with dedup |
| Research | `notebook_ask` | Grounded Q&A with cited sentences |
| Research | `notebook_evidence` | Evidence for one code: ranked units |
| Research | `notebook_uncoded` | Uncoded units ranked by margin |
| Research | `notebook_overlap` | Code overlap: flagged pairs and confusion |
| Research | `research_report` | Governance report: exhaustiveness, overlap, IRR, G3 audit |
| Coding | `coding_run` | Deductive coding run against a codebook version |
| Coding | `inductive_run` | Inductive pass: summaries, clusters, proposed codes |
| Coding | `codebook_promote` | Promote a proposed code (human gate) |
| Review | `review_execute` | Record one accept/override review decision |
| Release | `release_assess` | Compose every release gate; writes nothing |
| Release | `release_request` | Open a draft release pinned to the content hash |
| Release | `release_review` | Show the review packet: gates, waivers, next actions |
| Release | `release_execute` | Execute the release with a named approver |
| Release | `release_status` | Stage, release state, blockers, next command |
| Release | `release_compare` | Diff the manifests of two releases |
| Cycle | `research_cycle` | Full pipeline with halt gates; long-running, synchronous |
| Cycle | `research_demo` | Narrated demo pipeline; long-running, synchronous |
| Topics | `topics_build` | Cluster stored chunk embeddings into topics (offline BERTopic) |
| Topics | `topics_list` | List built topics with sizes, labels, and keywords |

The HTTP equivalents are listed in [API.md](API.md); the CLI command
paths live in the surface registry (`src/corpus_kb/registry/surfaces.py`),
the authoritative CLI↔MCP-name mapping. Each tool takes the same
parameters as its HTTP route; every tool returns the shared envelope its
catalogue row declares.

---

## Next steps

- [Install Corpus-KB](INSTALL.md)
- [Browser UI](UI.md)
- [Notebooks console](NOTEBOOKS.md)
- [Ingestion pipeline and strategies](INGESTION.md)
- [Admin guide: configuration and maintenance](ADMIN.md)
- [API reference with curl examples](API.md)
- [Development guide](DEVELOPMENT.md)
- [FAQ](FAQ.md)
