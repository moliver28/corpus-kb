---
name: corpus-admin
description: Set up and maintain Corpus-KB projects in the master database. Use when the user wants to add a project (provision), list or switch projects, apply migrations, re-embed chunks, back the database up, check event-store health, or run engine diagnostics.
---

# Corpus Admin

Set up and maintain projects. A project is one slug in the master
database. One server on one port serves every project. These commands
are safe to run any time; none of them deletes data without saying so
first.

## Steps

1. Pick the project. Pass `-p <slug>` when the command takes it. Commands
   without `-p` use the active project (`corpus-rag use <slug>`), or the
   slug in the folder's `.claude/corpus.json` when one exists.

2. Add a project:

   ```bash
   corpus-rag provision <slug> --backend duckdb
   ```

   The first call creates (or adopts) the master database, applies the
   schema, and registers the port. Every later call only adds the project
   row. Do not choose a port or a database name. The backend is always
   `duckdb`. On failure the output prints the exact cleanup command.

3. Everyday lifecycle:

   ```bash
   corpus-rag list                 # master database, port, up or down, projects
   corpus-rag use <slug>           # set the active project
   corpus-rag serve                # start the master server now
   corpus-rag stop                 # stop it; this stops every project
   ```

4. Maintenance:

   ```bash
   corpus-rag migrate                        # pending migrations for the master database
   corpus-rag reembed -p <slug> [--limit N]  # rebuild missing vectors
   corpus-rag backup [--keep N]              # DuckDB file copy of the master database (keep the newest N copies)
   corpus-rag events -p <slug>               # event-store health
   corpus-rag doctor -p <slug>               # engine diagnostics for the master database
   ```

   On DuckDB the plugin stops the master server first (one writer per
   file) and says so.

5. Check the result with `corpus-rag status -p <slug>`. It reports the
   doctor verdict, the counts, the queue, and what changed since the
   last status.

## The op inventory

Do not hard-code op names or counts; ask the engine at run time:

```bash
corpus-rag ops                  # every op, one line each, live count
corpus-rag ops --family search  # one family
corpus-rag op <name> -p <slug> key=value ...
```

`op` validates the name and arguments against the live inventory. It
sends one HTTP call to the master server and prints the result envelope.
Long ingest ops get a 7200 second timeout.

## Evidence rule

Only participant sessions are evidence. Cite them as `[S:<source-slug>]`
in anything you write from a study. Never present a summary or an
inference as a participant quote.

## Notes

- `provision --project-id <id>` keeps the 0.7.x raw-table behavior; the
  standalone name for it is `raw-provision`.
- The master server keeps running until `corpus-rag stop`.
- The plugin never prints a password: DSNs come out masked.
