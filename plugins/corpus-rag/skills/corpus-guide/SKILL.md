---
name: corpus-guide
description: Find the right corpus command for a goal in plain words. Use when the user is not sure which command to run, asks "what can corpus do", says "how do I do X in corpus", "which operation", or wants to search, ask a question, ingest files, find themes, duplicates, or topics, or export results, or is new to the plugin.
---

# Corpus Guide

Turn a goal in plain words into the right corpus command. The engine
has a guide op; this skill wraps it in plain language.

## Steps

1. Collect the goal in one sentence. The user's own words are fine; no
   command names needed.
2. Run the guide:

   ```bash
   corpus-rag guide "<goal>"
   ```

   The answer lists ranked matches. Each row has `name`, `why`,
   `score`, and `cli`. The `cli` value is the exact command to run.
3. Read the output's last line. It is the engine's `Next step`. Follow
   it when you are unsure what to do after the list.
4. Read the `status` field. When it says `ambiguous`, more than one
   command fits. Present the close rows and ask the user which one
   matches the goal. Do not pick for them.
5. When the status says `resolved`, present the top match: what the
   command does, why it fits, and its `cli` line. Offer to run it.
6. Run the chosen command for the user (add `-p <slug>` when the study
   is known). Read parameter names from the `cli` line or from
   `corpus-rag ops`. Do not guess parameter names.
7. When the status says `insufficient`, say so honestly. Ask the user
   to reword the goal, or list every command with `corpus-kb operations`.

## Notes

- The user may say "I don't know what corpus can do". That is the main
  use of this skill. Start from their goal, not from command names.
- `guide` needs no study slug and touches no database. It is safe to
  run first in a new folder.
- Engine down? Run `corpus-rag status`, then tell the user what you saw.
