# Install Corpus-KB

This guide takes you from a clean machine to a running Corpus-KB server. The current release targets **Python 3.11.5 or newer** and **Ollama** for local embeddings. The shipped storage engine is **DuckDB** — one local file, no Docker. Postgres 17 with pgvector and Apache AGE stays an opt-in engine. This page carries the Postgres walk-through. The DuckDB quickstart lives in [STORAGE-BACKENDS.md](STORAGE-BACKENDS.md).

## The fast path: pipx

Skip the clone. You need [pipx](https://pipx.pypa.io/), [Ollama](https://ollama.com/download), and Docker. Then run three commands:

```bash
pipx install "corpus-kb[duckdb]"
corpus-kb quickstart
corpus-kb demo-kb
```

`quickstart` checks your machine, adopts a database, and pulls the
models. It names the fix for any missing piece. `demo-kb` loads the
sample library and proves search works.

The default models are `qwen3-embedding:4b` for vectors and `qwen3:4b`
for answers. Each one downloads about 2.5 GB through Ollama. No Docker?
Answer yes when quickstart offers the local DuckDB file — it is the
default. Or run `corpus-kb setup --backend duckdb` first, then re-run
quickstart. A later `corpus-kb setup` can also pull the extraction
weights (GLiNER2 and Relex, about 4 GB together).

The rest of this page is the manual path from a clone.

## Contents

- [The fast path: pipx](#the-fast-path-pipx)
- [The uv path](#the-uv-path)
- [Two database paths: 5433 (compose) vs 5432 (native)](#two-database-paths-5433-compose-vs-5432-native)
- [No Docker? The DuckDB path](#no-docker-the-duckdb-path)
- [Prerequisites](#prerequisites)
- [Step 1: Install Postgres 17](#step-1-install-postgres-17)
- [Step 2: Create the database and user](#step-2-create-the-database-and-user)
- [Step 3: Clone and install Corpus-KB](#step-3-clone-and-install-corpus-kb)
- [Step 4: Load the schema](#step-4-load-the-schema)
- [Step 5: Install and start Ollama](#step-5-install-and-start-ollama)
- [Step 6: Configure Corpus-KB](#step-6-configure-corpus-kb)
- [Step 7: Start the server](#step-7-start-the-server)
- [Step 8: Ingest and search](#step-8-ingest-and-search)
- [Run the whole app in Docker](#run-the-whole-app-in-docker)
- [Update an existing install](#update-an-existing-install)
- [Troubleshooting](#troubleshooting)
- [Next steps](#next-steps)

All commands assume you are at the repo root.

## The uv path

[uv](https://docs.astral.sh/uv/) can drive the clone path instead of pip. Two snags hit uv users:

- uv may pick a Python that torch cannot install on. Pin 3.12 first: `uv python pin 3.12`.
- A `uv venv` carries no `pip` module. `corpus-kb setup` used to stop there. It now falls back to `uv pip install --python <venv python>`.

The uv recipe:

```bash
uv python pin 3.12
uv sync --extra duckdb
source .venv/bin/activate  # on Windows: .venv\Scripts\activate
corpus-kb setup --backend duckdb
```

`uv sync` builds `.venv` and installs corpus-kb with the DuckDB engine. Run setup from that venv. See the DuckDB quickstart in [STORAGE-BACKENDS.md](STORAGE-BACKENDS.md).

## Two database paths: 5433 (compose) vs 5432 (native)

Pick one before you start. Ports differ, and the port tells you which path is live.

- **Compose path (default).** You have Docker. Run `corpus-kb setup`. It
  starts the bundled Postgres container and loads the schema. The container
  listens on 5432 inside; compose publishes it on host port **5433**. The
  packaged config already points at 5433, so it works unchanged. The manual
  steps in Step 1 and Step 2 below are then not needed.
- **Native path.** You have no Docker, or you run your own Postgres. It
  usually listens on **5432**. Follow Step 1 and Step 2, then set
  `CORPUS_KB_DATABASE_URL` so the runtime and `corpus-kb doctor` target
  your server.

The full contract (ports, exit codes, vocabularies) lives in
[OPERATIONS.md](OPERATIONS.md).

## No Docker? The DuckDB path

One command, no containers, no Postgres. Corpus-KB lives in one local
file, and the event store sits beside it:

```bash
corpus-kb setup --backend duckdb
```

The run does five things:

- Installs the `duckdb` extra if it is missing.
- Creates the analytics file and applies its migrations.
- Creates the SQLite event store (`<file>.events.db`).
- Pre-installs the `fts` extension.
- Writes the config pair into `config.yaml`.

One confirmation covers the run. Re-running is safe.

Scripts and CI can skip the prompt: add `--yes` to answer every
confirmation. Interactive runs keep the prompt.

Pick the file location with `--dsn` (a bare path or a `duckdb:///` DSN):

```bash
corpus-kb setup --backend duckdb --dsn C:/data/kb.duckdb
corpus-kb setup --backend duckdb --dry-run   # preview every step
```

Then check the install with `corpus-kb doctor` and start the server
with `corpus-kb start`. Exact-scan search stays fast to about 100k
chunks; above that, the Postgres path fits better. The doctor prints
this size hint for your corpus. See [ADMIN.md](ADMIN.md), "DuckDB
backend: setup and doctor", for the full check list.

Ollama is still the embedder: install it and pull your embedding model
as in Step 5.

---

## Prerequisites

- Postgres 17+ with pgvector and Apache AGE extensions
- Python 3.11.5+
- Ollama

---

## Step 1: Install Postgres 17

### Installing on macOS

```bash
brew install postgresql@17
brew services start postgresql@17
```

### Ubuntu / Debian

```bash
sudo apt update
sudo apt install -y postgresql-17 postgresql-17-pgvector postgresql-17-age
sudo systemctl start postgresql
```

### Windows

1. Download the installer from [postgresql.org/download/windows](https://www.postgresql.org/download/windows/).
2. Run the installer and note the superuser password.
3. pgvector and AGE Windows builds are available from their respective GitHub releases. Install them into the Postgres extension directory, or use the community Windows package.

### Docker (any platform)

```bash
docker run -d --name corpus-postgres \
  -e POSTGRES_USER=corpus_user \
  -e POSTGRES_PASSWORD=corpus_pass \
  -e POSTGRES_DB=corpus_kb \
  -p 5432:5432 \
  pgvector/pgvector:pg17
```

Apache AGE inside Docker requires a custom image or installing the AGE extension after the container starts. The community AGE image is `apache/age:release_PG17`.

---

## Step 2: Create the database and user

Connect as the `postgres` superuser and run:

```sql
CREATE DATABASE corpus_kb;
CREATE USER corpus_user WITH PASSWORD 'corpus_pass';
GRANT ALL PRIVILEGES ON DATABASE corpus_kb TO corpus_user;

\c corpus_kb

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
-- For Apache AGE:
CREATE EXTENSION IF NOT EXISTS age;

GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO corpus_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO corpus_user;

-- Postgres 15+ revoked CREATE on the public schema from non-owners by
-- default (PG 14 and older granted it to PUBLIC). Without this grant the
-- first event-store write dies with "permission denied for schema public".
GRANT CREATE ON SCHEMA public TO corpus_user;

-- Future objects created by migrations and the event store get the same
-- privileges automatically.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO corpus_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO corpus_user;
```

Your connection string will be:

```text
postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb
```

---

## Step 3: Clone and install Corpus-KB

```bash
git clone https://github.com/moliver28/corpus-kb.git
cd corpus-kb
python -m venv .venv
source .venv/bin/activate  # on Windows: .venv\Scripts\activate
pip install .
```

All remaining commands in this guide run from the repo root.

This installs the plain package without dev tools. Contributors who want editable mode and pytest can install `[dev]`. `[postgres]` installs the Postgres stack for this engine: asyncpg, pgvector, psycopg, and the `eventsourcing[postgres]` event store. The DuckDB path does not need it. `[parse]` installs the file partitioner (PDF, DOCX, PPTX, and plain text) for the default ingest path. The plugin route is `corpus-rag engine extra parse`.

The base install leaves three niche packages out: google-auth, python-pptx, and defusedxml. Each now lives in a focused extra. `[pptx]` adds local PPTX deck parsing through the `pptx_structure` strategy. `[slides]` adds Google Slides ingest and includes the PPTX dependencies. `[refi-qda]` adds REFI-QDA XML project import. The plugin route is `corpus-rag engine extra <name>`.

```bash
pip install -e ".[dev]"
```

The browser pages and the notebooks console are separate extras:

```bash
pip install ".[ui,notebook]"
```

Without them, the server runs headless and logs one line per missing extra.

---

## Step 4: Load the schema

The easiest way is the compose path: `corpus-kb setup` starts the bundled
Postgres and runs every migration. Skip to Step 5.

On the native path, use the migration runner with your server's URL
(native Postgres listens on 5432):

```bash
export CORPUS_KB_DATABASE_URL=postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb
python src/corpus_kb/_setup/migrate.py
```

Migrations are idempotent — re-running is a no-op. They are tracked in `corpus.schema_migrations`.

Alternatively, load the schema SQL manually:

```bash
psql -d postgresql://corpus_user:corpus_pass@localhost:5432/corpus_kb \
  -f src/corpus_kb/migrations/001_corpus_schema.sql
```

This creates the projection tables plus tenants, event-sourcing checkpoint, DLQ, idempotency, tags, and metadata tables. It also enables RLS policies and inserts the default tenant placeholder.

### Using the installer

You can also let the installer handle database creation and migrations:

```bash
corpus-kb doctor            # read-only diagnostics
corpus-kb setup             # guided setup with plain package install
corpus-kb setup --with-dev  # contributors: editable dev install (Postgres only)
```

The installer detects your hardware profile and installs the plain package by default. Add `--with-dev` for an editable dev install on the Postgres path. It creates the database if needed and runs migrations. It then pulls the recommended Ollama model and writes the adopted database pair into `config.yaml` in your working directory.

Two honesty rules hold on every setup path:

- **No pull with Ollama down.** Setup probes `http://localhost:11434/api/tags` first. When no server answers, it runs no `ollama pull` (a pull would auto-start the Ollama app). It prints the fix instead: start Ollama, then run `corpus-kb models pull <model>`.
- **One config file.** Setup writes `config.yaml` where the runtime reads it (your working directory, or the file `CORPUS_KB_CONFIG` names). It never writes `~/.corpus-kb/config.yaml`. That legacy file is not read. When it exists, setup prints one line. Merge its values into `config.yaml` by hand.

The root `scripts/install.py` file still exists as a deprecation shim: it warns and delegates to `corpus_kb._setup.install`.

---

## Step 5: Install and start Ollama

Download Ollama from [ollama.com](https://ollama.com) and start it.

One rule decides the model: **the schema fits one model width.** The
default model is `qwen3-embedding:4b`, and it downloads about 2.5 GB
through Ollama:

```bash
ollama pull qwen3-embedding:4b     # the shipped default
```

`qwen3-embedding:4b` is the shipped config default and the installer's
recommendation for every profile. Any other model width needs a schema
migration first; ingest raises a `config_error` that names the fix. Two
guards catch a mismatch early — the ingest write path and the `corpus-kb
doctor` "embedding dimensions vs schema" check. The full model↔schema matrix
lives in [ADMIN.md](ADMIN.md); the guard behavior is summarized in
[OPERATIONS.md](OPERATIONS.md).

---

## Step 6: Configure Corpus-KB

Create or edit `config.yaml` at the repo root. The connection string below
targets the **compose** path (host port 5433). On the **native** path, use
port 5432 instead — or skip the file edit and export
`CORPUS_KB_DATABASE_URL`:

```yaml
server:
  transport: http
  host: localhost
  port: 8010

database:
  # compose path (default): the bundled container publishes 5433.
  # native path: change 5433 to 5432.
  connection_string: "postgresql://corpus_user:corpus_pass@localhost:5433/corpus_kb"

embedding:
  provider: ollama
  # The shipped default. Other widths need a schema migration (see
  # docs/ADMIN.md, model-schema matrix).
  model: qwen3-embedding:4b
  dimensions: 2560
  base_url: http://localhost:11434
  batch_size: 32

retrieval:
  rrf_k: 60

graph:
  backend: postgres
  ontology_path: config/ontology.yaml

extraction:
  backend: ml
```

Every key above has a live consumer. The full reference (including keys this
sample omits) is [ADMIN.md](ADMIN.md).

You can also use environment variables. These override some values in `config.yaml` — the definitive table lives in [ADMIN.md](ADMIN.md):

| Variable | Maps to |
|----------|---------|
| `CORPUS_KB_DATABASE_URL` | `database.connection_string` |
| `CORPUS_KB_EMBEDDING_MODEL` | `embedding.model` |
| `CORPUS_KB_EMBEDDING_DIMENSIONS` | `embedding.dimensions` |
| `CORPUS_KB_OLLAMA_HOST` | `embedding.base_url` |
| `CORPUS_KB_GRAPH_BACKEND` | `graph.backend` |
| `CORPUS_KB_HOST` | `server.host` |
| `CORPUS_KB_PORT` | `server.port` |

`corpus-kb doctor` honors the same precedence as the runtime (env wins over
config), so with `CORPUS_KB_DATABASE_URL` set it diagnoses that deployment.

---

## Step 7: Start the server

HTTP mode (starts HTTP + JSON-RPC socket + projections):

```bash
corpus-kb start --transport http --port 8010
```

MCP stdio mode for editor agents: `corpus-kb --transport stdio`.
The server registers every catalogue operation as an MCP tool and serves
them over stdin/stdout. The config files in `mcp-configs/` and the root
`opencode.json` launch exactly this command. HTTP stays available side
by side (see [API.md](API.md)).

A built browser SPA is served at `http://localhost:8010/app/` (build
steps in [UI.md](UI.md)). With `[notebook]`,
marimo notebooks appear at `/notebooks` (see [NOTEBOOKS.md](NOTEBOOKS.md)).

---

## Step 8: Ingest and search

Ingest a file:

```bash
curl -X POST http://localhost:8010/api/ingest/file \
  -H "Content-Type: application/json" \
  -d '{"file_path": "src/corpus_kb/server_wiring.py"}'
```

Search:

```bash
curl -X POST http://localhost:8010/api/search \
  -H "Content-Type: application/json" \
  -d '{"query": "how does startup work"}'
```

Run SQL:

```bash
curl -X POST http://localhost:8010/api/query/sql \
  -H "Content-Type: application/json" \
  -d '{"sql": "SELECT source_type, COUNT(*) FROM documents GROUP BY source_type"}'
```

---

## Run the whole app in Docker

This path runs the server and Postgres from one compose file. It fits an
amd64 NAS (Synology Container Manager, DSM 7.2+) or any Docker host. You
need the repo checked out on the build machine. The build compiles the
app image from source, so no Python install is needed on the host. You
do need Node 24 and pnpm once, because the image embeds the built
browser app. Get Node from [nodejs.org](https://nodejs.org/en/download)
and pnpm with `npm install -g pnpm`. Build it before the first image
build:

```bash
pnpm -C ui_src install
pnpm -C ui_src build
```

The default stack does not change. `docker compose up -d` starts Postgres
only. This matches what `corpus-kb setup` does today.

### Start the full app

```bash
docker compose --profile app up -d --build
```

This builds the app image, starts Postgres, waits for the health checks,
and starts the server. The first build takes several minutes. Then open
this on the Docker host:

```
http://localhost:8010/app/
```

The server binds `0.0.0.0:8010` inside the container. The API has no
login. Anyone who can reach the port can read and delete data. Compose
publishes port 8010 on the host loopback address only. Keep the port off
the public internet. Keep the container port at 8010: the compose health
check probes `127.0.0.1:8010`, so a different port leaves the container
permanently unhealthy.

### Serve the app on your LAN (opt-in)

Compose reads the publish bind from `CORPUS_KB_PUBLISH_BIND`. To serve
the UI on your LAN, create a `.env` file next to `compose.yaml` with one
line:

```
CORPUS_KB_PUBLISH_BIND=0.0.0.0
```

Run `docker compose --profile app up -d --build` again. Then open
`http://<nas-ip>:8010/app/` from a LAN device. Never forward this port
to the public internet. To go back to loopback-only, delete the line.

On Synology, set `CORPUS_KB_PUBLISH_BIND=0.0.0.0` in the Container
Manager project environment instead.

### Search without Ollama (degraded mode)

The container starts and serves without Ollama. Search then uses the
full-text arm only. Vectors stay zero until an Ollama serves the
embedder. The app stays usable, but semantic recall is weaker.

### Add Ollama to the stack

```bash
export CORPUS_KB_OLLAMA_HOST=http://ollama:11434
docker compose --profile app --profile ollama up -d --build
docker compose exec ollama ollama pull qwen3-embedding:4b
```

The model pull is large (over 2 GB). It runs once; the `ollama_data`
volume keeps the model across restarts. On Synology, set
`CORPUS_KB_OLLAMA_HOST` in the Container Manager project environment
instead of `export`. The app reads it as `embedding.base_url`.

`CORPUS_KB_OLLAMA_HOST` rewires the embedder only. Reranking reads
`reranking.base_url` from `config.yaml` (default
`http://localhost:11434`). If you enable reranking in this stack, set
`reranking.base_url` to the same Ollama URL. Otherwise the stage
degrades to the un-reranked order.

### Project name and existing volumes

The compose files pin the project name to `corpus-kb`. Docker otherwise derives the name from the directory of the first `-f` file. A clone and a pipx install then produced two different volume prefixes (`corpus-kb_postgres_data` and `corpus_kb_postgres_data`).

The pin does not move data. After an upgrade, the stack starts with an empty volume unless you copy the old one. Volume names are `<project>_postgres_data` and `<project>_ollama_data`. Run `docker volume ls` to see the old names. A clone used the checkout directory name, for example `corpus-debug_postgres_data`. A pipx install used `corpus_kb_postgres_data`.

Stop the old stack first. Pass the OLD project name, because the new file pins the new one:

```bash
docker compose -p corpus_kb down
```

Copy the old data into the pinned-name volume. Replace the source with your old volume:

```bash
docker volume create corpus-kb_postgres_data
docker run --rm \
  -v corpus_kb_postgres_data:/from \
  -v corpus-kb_postgres_data:/to \
  alpine sh -c 'cp -a /from/. /to/'
```

Repeat the copy for `ollama_data` (target `corpus-kb_ollama_data`) if you keep the pulled model. Start the stack again and check the data. Then remove the old volumes:

```bash
docker volume rm corpus_kb_postgres_data
```

If the stack has no data worth keeping, skip the copy. Start the stack, then remove the old volumes.

### Stop and delete data

```bash
docker compose --profile app --profile ollama down -v
```

`down` stops the containers. `-v` deletes the `postgres_data` and
`ollama_data` volumes. Data deleted this way cannot be recovered.

---

## Update an existing install

`corpus-kb update` plans the update for your install flavor, applies the
pending migrations, and verifies the store. Always start with the plan:

```bash
corpus-kb update --dry-run
```

The plan names the upgrade steps for the flavor it detects. Run those
steps, then run `corpus-kb update` again without `--dry-run`. That run
applies the store migrations and prints the restart guidance.

`corpus-kb update --upgrade` runs the upgrade steps for you. That run
stops after the steps and prints the restart guidance. Run
`corpus-kb update` again to apply the migrations under the new code. The
command never continues in a process whose install it just replaced.

`--upgrade` has guards:

- **Editable (git clone).** The command refuses when the checkout has
  uncommitted changes. It pulls the source and reinstalls the package.
- **pipx.** `pipx upgrade corpus-kb` upgrades from PyPI once the release
  exists.
- **Compose.** The command refuses. Its steps would recreate the
  container that runs the command. Run the compose steps on the host.
  The plan reports the pinned images. You edit the image pins in
  `compose.yaml` yourself. The pinned project name can orphan old
  volumes; copy them once (see
  [Project name and existing volumes](#project-name-and-existing-volumes)).

The server refuses to start when the store is newer than the code. The
error names the extra store migrations. Update the app first, or restore
the store backup. This guard protects your data from partial serve.

---

## Troubleshooting

### `No database connection string` on startup

Set `CORPUS_KB_DATABASE_URL` or add `database.connection_string` to `config.yaml`.

### `permission denied for schema public`

Postgres 15+ no longer grants CREATE on `public` to ordinary roles. As the
superuser, on the `corpus_kb` database, run:

```sql
GRANT CREATE ON SCHEMA public TO corpus_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO corpus_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO corpus_user;
```

The setup and research commands print this exact remediation when they hit
the permission wall.

### `pgvector` or AGE extension missing

Re-run `CREATE EXTENSION` as a superuser on the `corpus_kb` database.

### `relation "documents" does not exist`

Load the schema via migrations (`python src/corpus_kb/_setup/migrate.py`) or manually (`psql -f src/corpus_kb/migrations/001_corpus_schema.sql`) before starting the server.

### Ollama connection errors

The server starts without Ollama, but search falls back to full-text only until Ollama is available. Check that `ollama serve` is running and reachable at the configured `base_url`.

### Port already in use

Change `--port` or set `CORPUS_KB_PORT`. The JSON-RPC socket uses `port + 1000` on
Windows (9010 when the HTTP port stays at the default 8010).

---

## Next steps

- Read the [Features overview](FEATURES.md)
- Browse the [API reference](API.md)
- Learn how to operate the system in [Admin](ADMIN.md)
- Ports, exit codes, vocabularies, tenancy: [Operations](OPERATIONS.md)
- The novice path in the browser: [UI.md](UI.md)
- The daemon runbook and updater: [DEPLOYMENT.md](DEPLOYMENT.md)
