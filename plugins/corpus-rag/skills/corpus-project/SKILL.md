---
name: corpus-project
description: Find studies in the master database and build a meta-analysis project. Use for "what projects exist", "which studies covered X", or "meta-analysis across studies".
---

# Corpus Project

Use this skill to find studies in the master database and to build a
meta-analysis project from some of them.

## Find the studies

1. Read the study index with the read-only SQL route:

```bash
corpus-rag sql "SELECT slug, description, doc_count, chunk_count, date_min, date_max FROM master_project_index ORDER BY slug"
```

2. Show the user one row per study. Each row has a slug, a description,
   a document count, and a date range.

## Build the meta-analysis project

1. Create the meta-analysis project. Use a new slug:

Run the commands in order. Use the Corpus-kb virtual environment Python:

```bash
META_ID=$(python -c '
import asyncio, sys
from corpus_kb.master.state_store import project_id_for_slug
from corpus_kb.storage.connect import config_conn_str, open_pool_typed_store
from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID, load_config_or_pass
async def main():
    pool = await open_pool_typed_store(config_conn_str(load_config_or_pass(None)))
    print(await project_id_for_slug(pool, DEFAULT_TENANT_ID, sys.argv[1]))
    await pool.close()
asyncio.run(main())' <meta-slug>)
corpus-kb project-provision <meta-slug> --project-id "$META_ID"
```

The Python step writes the `research_projects` row. It sets both `name` and
`slug`. `project-claim` and `search --scope` need both.

2. Search every study for the research question. Keep the `doc_id` of each hit:

```bash
corpus-kb search "<research question>" --scope all --k 50 --json
```

3. Group the hit documents by study with the read-only SQL route. Replace the
   ids with the `doc_id` values from step 2:

```sql
SELECT m.slug, COUNT(DISTINCT c.doc_id) AS hits
FROM project_claims c
JOIN master_project_index m ON m.project_id = c.project_id
WHERE c.doc_id IN ('<doc id 1>', '<doc id 2>')
GROUP BY m.slug
ORDER BY hits DESC
```

4. Claim each chosen document into the meta-analysis project:

```bash
for d in <doc id 1> <doc id 2>; do corpus-kb project-claim "$d" <meta-slug>; done
```

5. Search inside the meta-analysis project. Then ask a question:

```bash
corpus-kb search "<question>" --scope <meta-slug>
corpus-kb ask "<question>"
```

`corpus-kb ask` has no scope flag. It answers from the whole pool, not
from the meta-analysis project only.

## Rules

- Confirm the study slugs with the user before step 4.
- A document can belong to more than one study. Check the group counts
  in step 3 before you claim documents.
