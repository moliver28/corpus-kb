# corpus-rag

The Corpus-KB plugin for Claude Code and ZCode. It connects your agent to a
local Corpus-KB engine: one master database and one server for every
project. The plugin adds a project registry, one server manager, and an op
runner. Ingest, search, ask, migrate, back up, and chunk-code each project
by slug. A new project can reference earlier projects with no re-ingest.

This plugin is built fresh in this repository. The repository is both the
engine and the plugin marketplace. One tag, `corpus-rag-v<version>`, marks the
engine commit for each plugin release.

## Start here

Find the right skill or command for your task.

| You want to | Use |
|---|---|
| Not sure which command fits your goal | `corpus-rag guide "<your goal in plain words>"` (corpus-guide skill) |
| List the studies and their date ranges | `corpus-rag sql "SELECT slug, description, doc_count, chunk_count, date_min, date_max FROM master_project_index ORDER BY slug"` (corpus-project skill) |
| Search one study | `corpus-kb search "<question>" --scope <slug>` |
| Search every study | `corpus-kb search "<question>" --scope all` |
| Build a meta-analysis across studies | corpus-project skill, "Build the meta-analysis project" |
| Find duplicate documents | `corpus-rag op duplicates_screen -p <slug>` (corpus-research skill) |
| Add documents to a study | corpus-ingest skill |
| Ask a question with citations | corpus-ask skill, or `corpus-kb ask "<question>"` |

Notes:

- `corpus-kb ask` has no `--scope` flag. It answers from the whole pool.
- `search --scope <slug>` needs an exact slug. An unknown slug does not fail. The search runs over all studies, and the result reports the scope as `all`.

## What it adds

- Skills: `corpus-guide`, `corpus-ask`, `corpus-admin`, `corpus-analyze`,
  `corpus-ingest`, `corpus-research`, `corpus-codify-study`,
  `corpus-codify-code`, `corpus-codify-export`.
- Commands: `/corpus-guide`, `/corpus-ask`, `/corpus-analyze`, `/corpus-ingest`.
- CLI: `corpus-rag` with `guide`, `provision`, `list`, `use`, `serve`, `stop`,
  `ingest`, `search`, `similar`, `ask`, `sql`, `status`, `events`, `doctor`,
  `migrate`, `reembed`, `backup`, `ops`, `op`, `connect`, `raw-provision`,
  `codify`, `engine install`.
- Hooks: small nudges that point at the right command at the right moment.

## Install

```bash
claude plugin marketplace add moliver28/corpus-kb
claude plugin install corpus-rag@corpus-kb
```

Then restart your agent. Full steps: [docs/PLUGIN.md](../../docs/PLUGIN.md).

## First run on a bare machine

The plugin assumes nothing is installed. `corpus-rag setup` and `corpus-rag bootstrap` install `uv` (which fetches Python 3.12), Ollama, and the `qwen3-embedding:4b` model when they are missing. The engine ships inside this plugin folder. The default storage is DuckDB.

## Engine connection

The plugin drives the `corpus-kb` CLI and MCP server. No engine yet? Install
one from the release tag (`--force` reinstalls and keeps the old folder):

```bash
corpus-rag engine install
```

Check the connection:

```bash
corpus-rag status
```

Print an MCP config to paste into a client (one entry that pins the master database):

```bash
corpus-rag connect
```

`engine_paths.py` resolves the engine in this order: the `engine_root`
userConfig (`CLAUDE_PLUGIN_OPTION_ENGINE_ROOT`), `$CORPUS_KB_REPO`, a dev
checkout two folders up, then `<state>/engine`.

## Reranking

Search reorders its top results with a cross-encoder reranker. Set the reranker to llama.cpp
with `reranking.backend: llamacpp` in your config overlay. Set it up once:

1. Install llama.cpp:

   ```bash
   brew install llama.cpp
   ```

2. Download the reranker model (about 639 MB):

   ```bash
   mkdir -p ~/models/rerank
   curl -L -o ~/models/rerank/Qwen3-Reranker-0.6B.Q8_0.gguf "https://huggingface.co/Voodisss/Qwen3-Reranker-0.6B-GGUF-llama_cpp/resolve/main/Qwen3-Reranker-0.6B.Q8_0.gguf"
   ```

3. Start the server and keep it running:

   ```bash
   llama-server -m ~/models/rerank/Qwen3-Reranker-0.6B.Q8_0.gguf --reranking --pooling rank --embedding --host 127.0.0.1 --port 8080
   ```

4. Check the server. The output must be `{"status":"ok"}`:

   ```bash
   curl -s http://127.0.0.1:8080/health
   ```

Without a running server, search skips reranking and uses the fused order.

## Study folders and hooks

Inside a study folder (a folder with a `.claude/corpus.json` that names a
registered study), the hooks work for you:

- Session start prints the study block: slug, document count, last ingest
  date, the evidence rules, and the skill list. It also returns the watch
  folders, so file changes fire.
- Every new or changed file in a watch folder queues for ingest. The next
  `corpus-rag` command sends the queue; a transcript reaches the research
  tables and plain search.
- Reading a transcript by hand nudges you toward `corpus-rag search`
  (3 nudges per session at most). Subagents get the evidence rules.
- A turn that read a transcript before any corpus call lands in the
  telemetry log, so `status` can tell you.
- Outside study folders the hooks exit before Python starts. A folder
  with transcripts but no corpus gets the setup offer once a day.

See `docs/PLUGIN.md` for the `.claude/corpus.json` keys, the queue, and
`corpus-rag drain`.

To silence a prompt lane for good, create a mark file in the plugin state
folder:

```bash
mkdir -p ~/.corpus-kb/plugin/marks
touch ~/.corpus-kb/plugin/marks/declined-ask   # or declined-analyze, declined-ingest
```

Set `"enabled": false` in `.claude/corpus.json` to silence every hook in
one folder. All hooks fail open. A broken hook never blocks your session.

## Development

```bash
pytest tests/            # stdlib-only suite (any Python 3.11+)
python scripts/plugin_manifest_gate.py   # from the repo root
```

From the repo root: `poe plugin-tests` runs both. The engine gates (ruff,
pyright, size ratchet, and friends) do not scan this plugin. It keeps its own
conventions and its own CI job.
