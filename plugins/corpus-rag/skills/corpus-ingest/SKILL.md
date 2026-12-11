---
name: corpus-ingest
description: Load files, folders, or web pages into one project. Use for "ingest", "add transcripts", "load my PDFs", "index this website", or VTT and SRT files.
---

# Corpus Ingest

Load documents into one project so `corpus-rag ask` and
`corpus-rag search` can find them. A project is one slug in the master
database. The engine stores a document one time: a file that an earlier
project already holds is added to this project with no new embedding.

## Steps

1. Pick the project. Pass `-p <slug>` when you know it. Otherwise the
   active project receives the files: set it once with
   `corpus-rag use <slug>`, or list projects with `corpus-rag list`. No
   project yet? Run `corpus-rag provision <slug>`.
2. One file:

   ```bash
   corpus-rag ingest "<path to file>" -p <slug>
   ```

3. A folder of files:

   ```bash
   corpus-rag ingest "<path to folder>" -p <slug>
   ```

4. A web page, through the op runner:

   ```bash
   corpus-rag op ingest_url -p <slug> url="<url>"
   ```

   Add `--json '{"crawl": true}'` to follow same-site links.
5. Check the result, then run status before you report:

   ```bash
   corpus-rag status -p <slug>
   ```

   The status line says how many files ingested and failed since the
   last status.

## File notes

- PDF, DOCX, PPTX, HTML, and text files work out of the box.
- Transcripts: `.vtt` and `.srt` files ingest as text. Keep their names
  clear (date and speaker help).
- Google Slides: export the deck to `.pptx` first, then ingest the file.
- Large folders: start with one folder, then check status before adding
  more.
- The plugin starts the master server when it is down; the first
  command may take a few seconds longer.

## Point a project folder at the project

Inside a project folder, the plugin hooks do the work for you. They
print the study block at session start and queue new and changed files
for ingest. They also nudge toward `corpus-rag search` instead of
reading transcripts by hand. A folder counts as a project folder when it holds a
`.claude/corpus.json` that names a registered project:

```bash
mkdir -p .claude
printf '{"slug": "my-study", "watch": ["interviews"]}' > .claude/corpus.json
corpus-rag provision my-study
```

The keys: `slug`, `watch` (folders to scan), `exclude` (glob list that
replaces the defaults), `auto_ingest` (default true), and `enabled`.
Set `enabled` false to silence every hook in this folder.

Do not call bare `corpus-kb ingest`. It hits the default database, not
the master database, and a stale `corpus-kb` can sit first on PATH.
