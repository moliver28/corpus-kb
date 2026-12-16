"""Operation contracts: the catalogue the parity gate and the inventory share.

Row types live in ``contracts.model``, the shared envelope tuples in
``contracts.envelopes``, and the rows themselves in
``contracts.catalogue`` (ingest + search), ``contracts.catalogue_documents``
(documents + graph), ``contracts.catalogue_release`` (release lifecycle),
``contracts.catalogue_research`` (research rows + the SKIP set),
``contracts.catalogue_topics`` (the Wave 4 topics family + the analysis
program's trends op), ``contracts.catalogue_ask`` (the UX Wave 1 ask
family), and the analysis program families
``contracts.catalogue_labeling`` / ``contracts.catalogue_classification``
/ ``contracts.catalogue_analysis`` (the Wave 0 registry skeleton plus
the analysis method register program's twelve method ops),
``contracts.catalogue_queue`` (the textbook program's ingest queue),
``contracts.catalogue_search_reads`` (the issue #182 search read pair),
``contracts.catalogue_calibrate`` (the issue #200 calibrate apply op),
``contracts.catalogue_coding`` (the issue #350 chunk-coding family),
``contracts.catalogue_prompt_test`` (the prompt-templating lane's
prompt-test op),
``contracts.catalogue_events`` (the issue #350 event-store health op),
and ``contracts.catalogue_upload`` (the multipart upload op, HTTP-only
by declared surface set — owner ruling 4a),
``contracts.catalogue_demo`` (the demo-load op, momus F8 close-out),
and ``contracts.catalogue_guide`` (the guide op, the catalogue front
door over the op finder).
This package assembles the FINAL catalogue: ``OPERATIONS`` is
the tuple every consumer (the parity gate, ``corpus-kb operations``)
iterates, so the test and the inventory can never diverge.
"""

from __future__ import annotations

from corpus_kb.contracts.catalogue import CORE_OPERATIONS
from corpus_kb.contracts.catalogue_analysis import ANALYSIS_OPERATIONS
from corpus_kb.contracts.catalogue_ask import ASK_OPERATIONS
from corpus_kb.contracts.catalogue_beliefs import BELIEFS_OPERATIONS
from corpus_kb.contracts.catalogue_calibrate import CALIBRATE_OPERATIONS
from corpus_kb.contracts.catalogue_classification import CLASSIFICATION_OPERATIONS
from corpus_kb.contracts.catalogue_coding import CODING_OPERATIONS
from corpus_kb.contracts.catalogue_conflicts import CONFLICTS_OPERATIONS
from corpus_kb.contracts.catalogue_dedup import DEDUP_OPERATIONS
from corpus_kb.contracts.catalogue_demo import DEMO_OPERATIONS
from corpus_kb.contracts.catalogue_documents import DOCUMENTS_OPERATIONS
from corpus_kb.contracts.catalogue_events import EVENTS_OPERATIONS
from corpus_kb.contracts.catalogue_guide import GUIDE_OPERATIONS
from corpus_kb.contracts.catalogue_labeling import LABELING_OPERATIONS
from corpus_kb.contracts.catalogue_models import MODELS_OPERATIONS
from corpus_kb.contracts.catalogue_project import PROJECT_OPERATIONS
from corpus_kb.contracts.catalogue_prompt_test import PROMPT_TEST_OPERATIONS
from corpus_kb.contracts.catalogue_queue import QUEUE_OPERATIONS
from corpus_kb.contracts.catalogue_release import RELEASE_OPERATIONS
from corpus_kb.contracts.catalogue_research import (
    RESEARCH_OPERATIONS,
    SKIPPED_OPERATIONS,
)
from corpus_kb.contracts.catalogue_search_reads import SEARCH_READ_OPERATIONS
from corpus_kb.contracts.catalogue_statements import STATEMENTS_OPERATIONS
from corpus_kb.contracts.catalogue_topics import TOPICS_OPERATIONS
from corpus_kb.contracts.catalogue_tune import EXTRACTION_TUNE_OPERATIONS
from corpus_kb.contracts.catalogue_upload import UPLOAD_OPERATIONS
from corpus_kb.contracts.model import (
    DEFAULT_TENANT_ID,
    ERROR_MAP,
    Operation,
    ParamSpec,
    SkippedOperation,
    SurfaceSpec,
    error_triplet,
    socket_method_for_mcp_tool,
    socket_method_for_op,
    surfaces_of,
)

OPERATIONS: tuple[Operation, ...] = (
    *CORE_OPERATIONS,
    *DOCUMENTS_OPERATIONS,
    *DEDUP_OPERATIONS,
    *RELEASE_OPERATIONS,
    *RESEARCH_OPERATIONS,
    *TOPICS_OPERATIONS,
    *LABELING_OPERATIONS,
    *CLASSIFICATION_OPERATIONS,
    *ANALYSIS_OPERATIONS,
    *ASK_OPERATIONS,
    *STATEMENTS_OPERATIONS,
    *CONFLICTS_OPERATIONS,
    *BELIEFS_OPERATIONS,
    *EXTRACTION_TUNE_OPERATIONS,
    *QUEUE_OPERATIONS,
    *PROJECT_OPERATIONS,
    *SEARCH_READ_OPERATIONS,
    *MODELS_OPERATIONS,
    *PROMPT_TEST_OPERATIONS,
    *CALIBRATE_OPERATIONS,
    *CODING_OPERATIONS,
    *EVENTS_OPERATIONS,
    *DEMO_OPERATIONS,
    *UPLOAD_OPERATIONS,
    *GUIDE_OPERATIONS,
)

__all__ = [
    "DEDUP_OPERATIONS",
    "DEFAULT_TENANT_ID",
    "ERROR_MAP",
    "OPERATIONS",
    "SKIPPED_OPERATIONS",
    "Operation",
    "ParamSpec",
    "SkippedOperation",
    "SurfaceSpec",
    "error_triplet",
    "get_operation",
    "socket_method_for_mcp_tool",
    "socket_method_for_op",
    "surfaces_of",
]


def get_operation(name: str) -> Operation | None:
    """Return the catalogue row for one operation name, or None."""
    for op in OPERATIONS:
        if op.name == name:
            return op
    return None
