"""The ``transcript_meta`` validator: research-transcript metadata sanity.

Research transcripts carry their units as chunk metadata (``speaker``,
``seq``, ``role``, ``is_codable``, ``role_basis`` — see
``pipeline.research_units``). This validator checks that metadata before
any write happens:

* every unit names a speaker (non-empty after strip);
* ``seq`` values are ints and strictly increase in document order;
* empty units (no text) are counted — reported as a warning, not failed;
* advisory findings (issue #792, never block ingest):
  ``moderator-talk-dominance``, ``unresolved-speaker-identity`` and
  ``pii-detected-unredacted``.

The checks ride the advisory channel: findings are data, the mode never
raises. Documents without transcript metadata pass untouched.
"""

from __future__ import annotations

import re

from .document import IngestDocument
from .validate import Finding

EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@(?:[\w-]+\.)+[\w-]+")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}(?!\w)")
_NON_CODABLE = frozenset({"moderator", "observer"})


def _chunk_finding(
    chunk_id: str | None, code: str, detail: str, *, severity: str = "error"
) -> Finding:
    # The meta validator emits per-chunk findings; one small builder keeps the
    # scan loop below under the xenon rank ceiling (the D rank was mine).
    return Finding(
        validator="transcript_meta",
        code=code,
        severity=severity,
        detail=detail,
        chunk_id=chunk_id,
    )


def _speaker_or_unlinked(
    meta: dict[str, object], chunk_id: str, unlinked: set[str]
) -> list[Finding]:
    # Per-chunk speaker scan, peeled out of the validator loop so the loop
    # itself stays under the xenon rank ceiling.
    findings: list[Finding] = []
    speaker = meta.get("speaker")
    if "speaker" in meta and (not isinstance(speaker, str) or not speaker.strip()):
        findings.append(
            _chunk_finding(chunk_id, "missing-speaker", f"chunk {chunk_id} carries no speaker")
        )
    if meta.get("identity_status") == "unlinked" and isinstance(speaker, str) and speaker.strip():
        unlinked.add(speaker.strip())
    return findings


def _seq_finding(
    meta: dict[str, object], chunk_id: str, previous_seq: int | None
) -> tuple[list[Finding], int | None]:
    """Validate one chunk's seq marker. Returns (findings, consumed_seq)."""
    seq = meta.get("seq")
    if seq is None:
        return [], previous_seq
    if not isinstance(seq, int) or isinstance(seq, bool):
        return (
            [
                _chunk_finding(
                    chunk_id,
                    "seq-not-int",
                    f"chunk {chunk_id} seq is not an int",
                )
            ],
            previous_seq,
        )
    findings: list[Finding] = []
    if previous_seq is not None and seq <= previous_seq:
        findings.append(
            _chunk_finding(
                chunk_id,
                "seq-not-increasing",
                f"chunk {chunk_id} seq {seq} does not follow seq {previous_seq}",
            )
        )
    return findings, seq


def transcript_meta_findings(doc: IngestDocument) -> list[Finding]:
    """Metadata sanity for research units: speaker, sequence, empty units."""
    findings: list[Finding] = []
    previous_seq: int | None = None
    empty = 0
    moderator_words = 0
    total_words = 0
    pii_chunks = 0
    unlinked: set[str] = set()
    doc_meta = doc.document.metadata or {}
    redacted_doc = bool(doc_meta.get("pseudonymized") or doc_meta.get("pii_redacted"))
    for chunk in doc.chunks:
        meta = chunk.metadata
        chunk_id = str(chunk.chunk_id)
        if not chunk.text.strip():
            empty += 1
        findings.extend(_speaker_or_unlinked(meta, chunk_id, unlinked))
        role = meta.get("role")
        if role in ("moderator", "observer", "participant", "unknown"):
            words = len(chunk.text.split())
            total_words += words
            if role == "moderator":
                moderator_words += words
        unredacted = not redacted_doc and not meta.get("pseudonymized")
        if (
            _is_codable(meta, role)
            and unredacted
            and (EMAIL_RE.search(chunk.text) or PHONE_RE.search(chunk.text))
        ):
            pii_chunks += 1
        seq_findings, previous_seq = _seq_finding(meta, chunk_id, previous_seq)
        findings.extend(seq_findings)
    findings.extend(
        _summary_findings(
            empty=empty,
            unlinked=unlinked,
            moderator_words=moderator_words,
            total_words=total_words,
            pii_chunks=pii_chunks,
        )
    )
    findings.sort(key=lambda f: (f.code, f.chunk_id or "", f.detail))
    return findings


def _summary_findings(
    *,
    empty: int,
    unlinked: set[str],
    moderator_words: int,
    total_words: int,
    pii_chunks: int,
) -> list[Finding]:
    """Corpus-level warnings, peeled from the validator for the rank ceiling."""
    findings: list[Finding] = []
    if empty:
        findings.append(
            _chunk_finding(None, "empty-unit", f"{empty} chunks hold no text", severity="warning")
        )
    if total_words and moderator_words / total_words > 0.5:
        share = round(100 * moderator_words / total_words)
        findings.append(
            _chunk_finding(
                None,
                "moderator-talk-dominance",
                f"moderator word share is {share}% (over 50%)",
                severity="warning",
            )
        )
    if unlinked:
        findings.append(
            _chunk_finding(
                None,
                "unresolved-speaker-identity",
                "unlinked speakers: " + ", ".join(sorted(unlinked)),
                severity="warning",
            )
        )
    if pii_chunks:
        findings.append(
            _chunk_finding(
                None,
                "pii-detected-unredacted",
                f"unredacted email or phone found in {pii_chunks} codable chunks",
                severity="warning",
            )
        )
    return findings


def _is_codable(meta: dict[str, object], role: object) -> bool:
    if role in _NON_CODABLE:
        return False
    raw = meta.get("is_codable")
    if isinstance(raw, bool):
        return raw
    return any(key in meta for key in ("role", "seq", "speaker"))
