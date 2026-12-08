// The degraded_excluded block and its plain words (W6). The search,
// ask, and research envelopes all carry the {count, reasons} shape
// (handlers/query_integrity.py DegradedExcluded, research batch + cycle
// receipts). This is the one shared reader: every surface maps the same
// server word to the same plain sentence, and an unknown server word
// never renders raw jargon — it renders as "Other reason: <word>".

import { strings } from "../strings";

/** The {count, reasons} block, exactly as the server sends it. */
export interface DegradedExcludedBlock {
  count?: unknown;
  reasons?: unknown;
}

/** One honest count cell -> 0 (an absent or junk cell never inflates). */
export function excludedCount(block: DegradedExcludedBlock | null | undefined): number {
  const count = block?.count;
  return typeof count === "number" && Number.isFinite(count) ? count : 0;
}

/** One reason cell -> its string, or "" for anything else. */
function reasonText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/**
 * The plain words for the impaired-arm reasons (the honest state: an
 * impairment can be present with count 0, so the reasons render on
 * their own, without the count banner).
 */
const REASON_WORDS: Record<string, string> = {
  "zero-query-embedding": strings.askReasonZeroQuery,
  "no-embedder": strings.askReasonNoEmbedder,
  "vector-arm-error": strings.askReasonVectorArmError,
  "degraded-filter-active": strings.askReasonFilterActive,
  "rerank-mode-generative-binary": strings.askReasonRerankBinary,
  "multi-query-rewriter-unavailable": strings.askReasonMultiQuery,
  "zero-embed-fallback": strings.askReasonZeroEmbedFallback,
  "research-embedder-abstains": strings.askReasonResearchAbstains,
};

/** The plain sentence for one server reason word (unknown -> other). */
export function reasonWord(raw: string): string {
  return REASON_WORDS[raw] ?? strings.askReasonOther.replace("{reason}", raw);
}

/** The reason words in the server's own order ("" cells dropped). */
export function excludedReasons(block: DegradedExcludedBlock | null | undefined): string[] {
  const reasons = block?.reasons;
  if (!Array.isArray(reasons)) return [];
  return reasons.map(reasonText).filter((reason) => reason !== "").map(reasonWord);
}
