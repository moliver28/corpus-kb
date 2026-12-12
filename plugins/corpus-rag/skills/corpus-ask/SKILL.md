---
name: corpus-ask
description: Answer questions with citations from the whole master corpus; ask has no per-study scope. Use when the user asks about their documents, reports, interviews, or transcripts, wants sourced answers, or says "ask my corpus".
---

# Corpus Ask

Answer a question with citations from the whole master corpus. The `ask`
command has no scope flag, so the answer can cite any study. To limit
search hits to one study, use `search -p <slug>` (see the corpus-project
skill). A project is one slug in the master database. The documents are
the files the user ingested into the project.

## Steps

1. Pick the study for search. Pass `-p <slug>` to `search` when the
   question is about one study. Set a default once with
   `corpus-rag use <slug>`, or list studies with `corpus-rag list`. A
   folder's `.claude/corpus.json` may name the study too.
2. Check the question is clear. If it is vague, run a search first:

   ```bash
   corpus-rag search "<topic words>" -p <slug>
   ```

   Use the hits to sharpen the question.
3. Ask the engine:

   ```bash
   corpus-rag ask "<the user's question>"
   ```

4. Read the answer. It arrives with source citations. Report the
   citations with the answer. Show the file or chunk the citation names.
5. If the answer says the corpus has no matching content, say that
   plainly. Do not invent sources. Offer to ingest more files (see
   corpus-ingest).

## Notes

- The plugin starts the master server when it is down; the first
  command may take a few seconds longer.
- The engine must be installed and reachable. Run `corpus-rag status` to
  check. See the plugin README for setup help.
- Degraded mode: without the embedding service the engine still searches
  with keywords. Answers may miss some sources. Say so when you see the
  degraded notice in the output.
- Do not call bare `corpus-kb ask` or `corpus-kb search`. They hit the
  default database, not the master database, and a stale `corpus-kb` can sit first
  on PATH.
