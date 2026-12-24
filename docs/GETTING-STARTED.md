# Getting started with Corpus-KB

Corpus-KB answers questions from your own files, with citations. This
page gets you there two ways: the browser for novices, the terminal for
everyone else. Pick one; you can switch at any time.

## Contents

- [The browser path](#the-browser-path)
- [The terminal quickstart](#the-terminal-quickstart)
- [Before you start: a database and an embedder](#before-you-start-a-database-and-an-embedder)
- [Run the demo](#run-the-demo)
- [Search and the graph](#search-and-the-graph)
- [Your own transcripts](#your-own-transcripts)
- [Where to go next](#where-to-go-next)

## The browser path

The browser app is built once from `ui_src/`. You build it once. Node 24
and pnpm are build-time tools only; get Node from
[nodejs.org](https://nodejs.org/en/download). Install the package, build
the app, then run two commands:

```bash
pip install -e .
pnpm -C ui_src install
pnpm -C ui_src build
corpus-kb setup
corpus-kb start
```

`corpus-kb setup` starts the bundled Postgres container and loads the
schema. `corpus-kb start` starts the server and opens your browser at
`http://localhost:8010/app/`. Set `CORPUS_KB_UI_OPEN=0` to keep the tab
closed.

The **Setup** stage shows the system's health in plain language. The
other stages — Ingest, Review, Scale, Ask, Analyze, Codebook, Release —
follow the research flow. Details: [UI.md](UI.md). The API and the CLI
cover every operation too (see the terminal path below).

## The terminal quickstart

From zero to a working system in about ten minutes. Each step is one
command. Each command says what it does and what success looks like.

1. Clone the repo.

   ```bash
   git clone https://github.com/moliver28/corpus-kb.git
   cd corpus-kb
   ```

2. Install the package.

   ```bash
   pip install -e .
   ```

   Success: `corpus-kb --version` prints a version number.

3. Start the database and load the schema.

   ```bash
   corpus-kb setup
   ```

   Success: the last line says the setup finished. The database answers
   on host port **5433**. No Docker? See [INSTALL.md](INSTALL.md) for
   the native-Postgres path.

4. Check the system.

   ```bash
   corpus-kb doctor
   ```

   Read-only checks. Success: every line says `OK` or `SKIP`. A `FAIL`
   line names its fix.

5. Pull an embedding model that fits the schema.

   ```bash
   ollama pull qwen3-embedding:4b
   ```

   Any qwen3 embedding model works. The width is picked automatically.
   Setup builds the store at the configured `embedding.dimensions`; the
   embedder asks the model for that width. A mismatch with an
   already-built store is caught at boot. `corpus-kb doctor` prints the
   fix. The model↔schema matrix is in [ADMIN.md](ADMIN.md).

6. Start the server.

   ```bash
   corpus-kb start --transport http --port 8010
   ```

7. Ingest the demo corpus from another terminal.

   The repo ships a two-interview demo corpus under `docs/demo-corpus/`.
   Ingest it through the standard pipeline:

   ```bash
   curl -X POST http://localhost:8010/api/ingest/file \
     -H "Content-Type: application/json" \
     -d '{"file_path": "docs/demo-corpus/interview_eastside.txt"}'
   ```

   Prefer one guided command? Stop here and run `corpus-kb research demo`.
   It ingests the same corpus, then codes it, reviews it, and answers one
   cited question (~5 minutes).

8. Search it.

   ```bash
   corpus-kb search "transportation food access"
   ```

   Success: ranked scored results. Add `--json` for the machine
   envelope.

Prefer one guided command instead? `corpus-kb quickstart` probes
Ollama, resolves Postgres, applies the schema, and prints the doctor
report. New to qualitative coding? Run `corpus-kb research demo` after
step 5; the demo needs a research-grade embedder.

## Before you start: a database and an embedder

The research pipeline needs two things on your machine before any command
works, and `corpus-kb doctor` verifies both (read-only diagnostics).

**1. A Postgres database.** Two first-class paths — pick whichever fits
your machine:

- **Docker path** (recommended if you have Docker):
  `corpus-kb setup` starts a bundled Postgres stack, creates the database,
  and runs migrations. Follow [INSTALL.md](INSTALL.md) if Docker is absent.
- **Bring-your-own path** (no Docker needed): point Corpus-KB at any
  Postgres 15+ server you already run by setting one environment variable.
  A native Postgres usually listens on 5432 (the bundled compose stack
  publishes 5433 instead — see [OPERATIONS.md](OPERATIONS.md)):

  ```bash
  export CORPUS_KB_DATABASE_URL=postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb
  ```

  Every research command and `corpus-kb doctor` honor it — doctor probes
  that deployment. The database user needs the grants from
  [INSTALL.md step 2](INSTALL.md) (on Postgres 15+ the `GRANT CREATE ON
  SCHEMA public` line is required).

**2. A research-grade embedder.** Any qwen3 embedding model works. The
width is picked automatically. Setup builds the store at the configured
`embedding.dimensions`; the embedder asks the model for that width.
Qwen3 models are trained to answer an exact-width request. The default
`qwen3-embedding:4b` matches the default width, so the common path needs
no config edit. The research pipeline needs models of 1024 dimensions or
more; every qwen3 embedding model qualifies. Pull the default:

```bash
ollama pull qwen3-embedding:4b
```

Switch models? Set `embedding.dimensions` to the new model's width
before setup, or let `corpus-kb doctor` name the fix when the pair
disagrees. The model↔schema matrix is in [ADMIN.md](ADMIN.md).

`corpus-kb doctor` reports the embedder config status with the exact fix
when something is off. It also counts degraded (zero-vector) chunks and
incomplete ingest runs. The demo fail-fasts with the same guidance if the
configured embedder would abstain.

## Run the demo

The fastest way to see the research pipeline is the narrated demo. It
bundles a two-interview mini corpus and a small codebook under
`docs/demo-corpus/`. It walks through ingest, coding, review, the
governance report, and a cited notebook answer (~5 minutes):

```bash
corpus-kb research demo
```

With the database and embedder from the previous section in place, no other
arguments are needed. Re-runs are safe: file and text hashes make
already-ingested files no-ops.

## Search and the graph

Two views answer questions after you ingest. Both are read-only.

**Search** finds passages. You type words; you get ranked text with
scores. Search mixes two signals. A word match is exact. A meaning match
finds rewords. Search runs in the browser app on the Ask page, in the
terminal with `corpus-kb search`, and through the MCP tools.

**The graph** shows claims as a map. An entity — a person, a place, an
idea — is a node. A stated link between two entities is an edge. From
one node you can walk outward: person → linked → place. The walk visits
near nodes first. You never write a query by hand; the tools build it.
The graph answers "who is connected to what". Search answers "where is
this said". Browser pages and details: [UI.md](UI.md) and
[FEATURES.md](FEATURES.md).

## Your own transcripts

Real transcripts go in as files. The sections below walk one full pass:
ingest, codebook, coding, review, and a cited answer. The full command
reference is [research/README.md](research/README.md).

### Ingest your first transcript

Transcripts go in as files. Supported text formats are `.txt`, `.md`,
`.vtt`, `.srt`, `.ass`, `.ttml`, `.sami`, `.csv`, `.json`, and `.docx`. A
plain-text transcript needs `Speaker: text` lines:

```bash
# one file
corpus-kb research ingest-transcript interviews/dana.txt

# a whole folder, watched for new drops
corpus-kb research ingest interviews/ --watch
```

The general-purpose front door for any file or directory is
`corpus-kb ingest <path>`. Add `--source-type transcript` to force the
transcript strategy. Add `--watch` to tail a folder with auto-heal of
embedding-outage failures. Add `--json` for machine-readable output. Its
exit codes are stable for scripting: `0` everything ingested, `1` partial
success, `2` total failure, `3` configuration error. Repair any chunks
degraded by an embedding outage afterwards with
`corpus-kb ingest-reembed`.

Ingest parses speaker turns and maps roles heuristically (the question-asker
becomes the moderator). It links question-answer exchanges and records
everything as events. Projections build the read models. Re-runs process
only new or changed files.

### Build a codebook

Two ways to get a codebook version:

1. **Inductive first pass** (optional `inductive` extra):
   - `corpus-kb coding inductive` clusters the corpus and proposes codes.
   - Promote with:
     `corpus-kb codebook promote --proposed-id <id> --name "Code name" --definition "..."`.
   - Small or homogeneous corpora may produce zero proposals (every unit
     clusters to noise). The command says so honestly and suggests adding
     transcripts or seeding directly.
2. **Direct seeding** from your own gold exemplars, as the demo does:
   - Codes need gold exemplar passages (quoted verbatim from your transcripts).
   - The deductive run builds prototypes from them.

For reliable automated thresholds you want at least 20 gold exemplars per
code. Below that, coding still runs but routes to review (see the demo).

### Run coding

```bash
corpus-kb coding run --codebook-version-id <uuid> [--project-id <uuid>]
```

The summary reports explicit / question-dependent / review splits. Assignments
land in the review queue whenever thresholds are gray, ambiguous, or
unreliable.

### Review assignments

```bash
corpus-kb review accept <assignment-id> --reviewer "your-name"
corpus-kb review override <assignment-id> --reviewer "your-name" --note "why"
```

### Ask the notebook

```bash
corpus-kb research ask "How do transportation problems shape food access?" \
  --project-id <uuid>
```

Every answer sentence carries an exchange-level citation (document, speaker,
timestamp/turn range). Add `--retrieval-only` for evidence without generation.

## Where to go next

- [UI.md](UI.md) — the browser app and its stage pages in detail.
- [OBSERVABILITY.md](OBSERVABILITY.md) — trace every operation with OpenTelemetry.
- [EVALUATION.md](EVALUATION.md) — score retrieval and answers on your own golden set.
- [NOTEBOOKS.md](NOTEBOOKS.md) — marimo notebooks served at `/notebooks`.
- [OPERATIONS.md](OPERATIONS.md) — ports, exit codes, and the operator's contract.
- [UNDERSTANDING-YOUR-REPORT.md](UNDERSTANDING-YOUR-REPORT.md) — every report field in plain language.
