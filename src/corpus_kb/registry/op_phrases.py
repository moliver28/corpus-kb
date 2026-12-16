"""What a user says when they want one operation (the ``guide`` op's phrase table).

One row per catalogue operation: the op name, then the phrases a person
types when they want that op, separated by ``|``. :mod:`corpus_kb.registry.
op_finder` matches a goal written in plain words against these phrases.
Each op's own name counts as one phrase too, so a row never needs to
repeat its name.

Authoring rules:

- Write what a new user types, not what the op does. Use short words.
- A phrase only one row owns is full evidence. A phrase many rows share
  cannot separate those rows, so give each row at least one phrase of
  its own.
- Spell a plural or a singular once. Word forms match by prefix
  (``duplicate`` also matches ``duplicates``).
- Every catalogue op has a row. ``tests/test_op_finder.py`` pins the set
  in both directions, so a new op is findable from the day it lands.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

_ROWS: Final[str] = """
# ingest
ingest_text: paste text | add some text | raw text | add notes by hand
ingest_file: add this file | load a file | add a pdf | load a pdf | add a document
ingest_directory: load a folder | folder of files | ingest a directory | add a folder | batch ingest
ingest_url: index a website | crawl a site | load a web page | add a link
ingest_status: what has been loaded | ingest status | ingest history | recent ingests
ingest_reembed: no vectors | missing vectors | re-embed | reembed | degraded chunks
ingest_reingest: new embedding model | re-ingest | reingest | redo the vectors | rebuild all vectors
ingest_upload: upload a file | upload through a form | multipart upload
ingest_run_status: async ingest | is the ingest finished | ingest run status
# search
search: search | talk about | participants say | find mentions | mentions | find the passage
ask: answer with citations | answer this | ask my corpus | give me an answer
query: route my question | vector sql or graph | routed query | query router
verify_answer: backed by my sources | is this answer backed | check the answer | check the claims
search_similar: passages like this | similar chunks | more like this | like this one
search_context: around each search hit | surrounding context | text around the hit | context chunks
lexical_similar: similar words | chunks with similar words | similar without vectors
lexical_duplicates: duplicate words | near-duplicate by words | duplicates without vectors
# documents and graph
list_documents: list my documents | show my documents | documents i have | list the files
delete_document: remove a document | delete a document | take a document out | delete one file
get_document_tags: what tags | document tags | show the tags
get_metadata: read the metadata | document metadata | show the metadata | metadata rows
dedup_retro: content hash | retro dedup | duplicate groups | document content sha
add_entity: add a person | add an entity | add a node | add to the knowledge graph
add_relation: link two entities | add a relation | connect two entities | add an edge
search_graph: search the graph | find an entity | graph search | find entities by name
get_entity_relations: relations of an entity | what relations | list the relations
graph_neighbors: who is mentioned | neighbors in the graph | connected to | nearby entities
graph_traverse: walk the graph | traverse the graph | graph traversal | hops from | follow the edges
# release
release_assess: ready to release | release gates | assess the release
release_request: open a draft release | draft release | request a release | start a release
release_review: release review | review packet | review the release
release_execute: execute the release | run the release | ship the release | named approver
release_status: release status | what stage | stage is the release | release state
release_compare: what changed between | compare two releases | diff the releases | release diff
# research
research_ingest_transcript: interview transcripts | load transcripts | add transcripts | vtt or srt
research_ingest: ingest a glob | glob of files | drop duplicates on ingest | watch a drop folder
coding_run: deductive | run the coder | code against a codebook | code my interviews
inductive_run: inductive | propose codes | open coding | codes from the data | summarize
codebook_promote: promote a code | turn a proposed code | real code | make a code official
research_report: research report | write the research report | write up the research | summarize
review_execute: accept decision | override decision | record a review decision | human accept
notebook_ask: coded chunks | ask the coded | ask the notebook | high confidence codes
notebook_evidence: evidence for one code | show the evidence | ranked evidence | evidence units
notebook_uncoded: still uncoded | uncoded units | missing code radar | units without a code
notebook_overlap: which codes overlap | overlapping codes | confusion between codes
research_cycle: run the whole research pipeline | research cycle | run the full pipeline
research_demo: narrated demo | research demo | demo pipeline | run the demo
# topics, labels, classifiers
topics_build: what themes come up | main themes | build topics | find the topics | topic model
topics_list: topic list | show the topics | topic sizes | topic labels
topics_trends: topics over time | topics changed over time | topic trends | topics by date
labeling_build: labeling functions | run the labels | weak supervision | build labels
labeling_list: chunk labels | list the labels | label probabilities | show the labels
labeling_lfs: which labeling functions | registered labeling functions | list the lfs
labeling_triage: labels for review | rank labels for review | weak labels need review
labeling_gold_check: against a gold set | gold dev set | check labels against gold
classification_build: few-shot classifier | seed labels | fit a classifier | few-shot
classification_list: classifier predictions | list the predictions | chunk predictions
analysis_backfill_dates: fill in missing dates | document dates | backfill dates | fix the dates
analyze_run: composed analysis | run the full analysis | analyze the corpus | composed report
analysis_select_method: rank the methods | pick a method | complexity cap | method for the task
analysis_route: which test | significant | statistical test | different between | correlation
keyphrases_extract: key phrases | keyphrases | main keywords | top terms | keyword extraction
lexical_classify: keyword classifier | tf-idf classifier | train a classifier on weak labels
neighbors_classify: nearest neighbors | knn | label by neighbors | similar labeled chunks
centroids_classify: nearest centroid | centroid labels | assign by centroid
clusters_inspect: clusters of similar chunks | cluster the chunks | inspect the clusters
duplicates_screen: find duplicate | near-duplicate | same interview twice | duplicate transcripts
outliers_rank: odd or unusual | outliers | unusual responses | strange answers | rank by distance
nli_classify: zero-shot | entailment | zero-shot labels | nli | textual entailment
contradictions_screen: contradictions | find contradictions | contradictions in the data
sentiment_screen: positive or negative | sentiment | were people positive | tone | negative feedback
survey_openend_codes: open-ended survey | open-ended answers | survey answers | free-text survey
usability_severity: usability findings | rate the findings | severity rating | how serious
emotion_tag: emotions | emotional tone | tag emotions | feelings
active_learn_next: label next | which chunks should i label | next batch to label | active learning
analysis_embed_meta: embed document summaries | meta embeddings | topic summaries for retrieval
# statements, conflicts, beliefs
statements_list: list every statement | show the statements | statement atoms | all statements
statements_timeline: when did we first say | statement history | chronological statements
statements_saturation: claims saturated | claim saturation | chao2 | richness of the claims
statements_merge: merge statements | minimal claim set | plan the claim merge
statements_logic: combine claims | conjunction | disjunction | negation | derive a claim
conflicts_scan: conflict with each other | find conflicting statements | scan for conflicts
conflicts_list: conflict flags | list the conflicts | recorded conflicts | show the conflict flags
conflicts_resolve: finalize one conflict flag | finalize a flag | resolve a conflict
beliefs_current: believe right now | current belief | what does the system believe | current stance
beliefs_timeline: stance | belief history | stance change over time | belief over time
beliefs_predict: will the next | next statement be | predict the next stance | posterior predictive
beliefs_compare: compare beliefs | beliefs about | compare posteriors | belief comparison
extraction_tune: tuning artifacts | mine confirmed decisions | confirmed decisions | exemplar seeds
# queue, projects, health
queue_enqueue: queue | queue a file | add to the queue | for later | queue for ingest
queue_status: queue | waiting in the queue | pending queue | queue rows | show the queue
queue_cancel: queue | cancel a queued | stop a queued | stop the ingest | remove from the queue
project_provision: create a new project | new project table | provision a project | set up a project
project_list: what projects do i have | list the projects | show my projects | what studies
project_drop: drop a project | delete a project | remove a project | drop the project table
project_claim: put this document in a project | add a document to a project | claim a document
project_claim_list: claims of each project | list the claims | project claims | claim list
project_merge: merge projects | merge one study into | combine two projects
project_route: active project | switch project | set the active project | current project
project_reference: project references | referenced documents | which documents does a project use
events_summary: event log | event store health | dead letters | checkpoints | event health
demo_load: load the sample corpus | sample corpus | load the demo | try the sample data
calibrate_apply: apply the tuned settings | calibration lock | apply the lock | apply calibration
# models
models_pull: download a model | pull a model | install a model
models_list: list the models | which models are installed | model sizes | how much ram
models_use: switch the model | use a different model | change the answer model
# coding
coding_embed_codebook: load my codebook | embed the codebook | validate the codebook
coding_pool: run pooling | pool the chunks | keyword hits for codes | reconcile coverage
coding_code_batch: batch of cells | code this batch | code the cells | cell coding
coding_reliability: inter-rater | reliability | alpha or kappa | coder agreement | check reliability
coding_calibrate_floors: calibrate the floors | pool floors | residual floors | calibrate one code
coding_saturation: saturated | saturation | stop coding | enough coding
coding_status: coding counts | coverage by disposition | saturation ratio | routes for the coder
coding_export: export the coded | coded data | export as rows | csv of the codes
coding_prompt_test: prompt template | run a prompt over samples | test a prompt template
prompt_render: render a prompt | show the prompt text | prompt digest
# guide
guide: which operation fits my goal | find the right operation | help me choose | where do i start
"""


def _parse(rows: str) -> dict[str, tuple[str, ...]]:
    """One op per line: ``name: phrase | phrase``. A ``#`` line only groups rows."""
    table: dict[str, tuple[str, ...]] = {}
    for line in rows.strip().splitlines():
        if line.startswith("#"):
            continue
        name, _, phrases = line.partition(": ")
        table[name] = tuple(phrase.strip() for phrase in phrases.split("|"))
    return table


OP_PHRASES: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(_parse(_ROWS))
