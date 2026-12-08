// Shapes for the GET /api/doctor envelope (tools/doctor_tools.py). The
// SPA reads only these fields; anything else stays in the JsonViewer.
// The typeguard keeps a drifted or unknown payload on the honest
// fallback path (review focus 5) instead of crashing the screen.
import { strings } from "../../strings";

/** One doctor probe row, exactly as the server sends it. */
interface DoctorCheck {
  name: string;
  status: string;
  detail: string;
  fix: string;
  doc: string;
}

/** The result object inside the doctor envelope. */
export interface DoctorResult {
  profile: {
    profile: string;
    recommended_model: string;
  };
  postgres: {
    reachable: boolean;
    message: string;
    extensions: Record<string, { installed: boolean; version: string }> | null;
  };
  ollama: {
    reachable: boolean;
    message: string;
  };
  /** Structured embedding facts (issue #183); absent on older servers. */
  embedding?: {
    model: string;
    /** The configured width; null when the config leaves it unset. */
    dimensions: number | null;
    /** True when the active provider cannot emit vectors right now. */
    degraded: boolean;
  };
  /** The reranker's active state from config; absent on older servers. */
  reranker?: {
    enabled: boolean;
    backend: string | null;
    model: string;
  };
  /** The W4 runtime capability block; absent on older servers. */
  capability?: CapabilityBlock;
  env: DoctorCheck;
  research_checks: DoctorCheck[];
  storage_checks: DoctorCheck[];
}

/**
 * The pinned runtime capability block (registry/capabilities/
 * capability_block.py): reachable plus one boolean per model class.
 */
export interface CapabilityBlock {
  ollama: {
    reachable: boolean;
    classes: {
      embed: boolean;
      generate: boolean;
      rerank: boolean;
    };
  };
  generated_at: string;
}

/** One table row for the detailed checks (stable key per position). */
export interface CheckRow {
  key: string;
  check: DoctorCheck;
}

function isCheck(value: unknown): value is DoctorCheck {
  if (typeof value !== "object" || value === null) return false;
  const c = value as Record<string, unknown>;
  return (
    typeof c.name === "string" &&
    typeof c.status === "string" &&
    typeof c.detail === "string" &&
    typeof c.fix === "string" &&
    typeof c.doc === "string"
  );
}

function isCheckList(value: unknown): value is DoctorCheck[] {
  return Array.isArray(value) && value.every(isCheck);
}

/** The `result` object of a house envelope, or undefined when absent. */
export function envelopeResult(data: unknown): unknown {
  if (typeof data === "object" && data !== null && "result" in data) {
    return (data as Record<string, unknown>).result;
  }
  return undefined;
}

/** True when the payload matches the doctor shape the screen renders. */
export function isDoctorResult(value: unknown): value is DoctorResult {
  if (typeof value !== "object" || value === null) return false;
  const r = value as Record<string, unknown>;
  const pg = r.postgres as Record<string, unknown> | undefined;
  const ol = r.ollama as Record<string, unknown> | undefined;
  const prof = r.profile as Record<string, unknown> | undefined;
  return (
    isCheck(r.env) &&
    isCheckList(r.research_checks) &&
    isCheckList(r.storage_checks) &&
    typeof prof === "object" &&
    prof !== null &&
    typeof prof.profile === "string" &&
    typeof prof.recommended_model === "string" &&
    typeof pg === "object" &&
    pg !== null &&
    typeof pg.reachable === "boolean" &&
    typeof pg.message === "string" &&
    typeof ol === "object" &&
    ol !== null &&
    typeof ol.reachable === "boolean" &&
    typeof ol.message === "string"
  );
}

/** Every check in the server's own order: env, research, storage. */
export function allChecks(result: DoctorResult): CheckRow[] {
  return [result.env, ...result.research_checks, ...result.storage_checks].map(
    (check, index) => ({ key: String(index), check }),
  );
}

/** The research width (src/corpus_kb/dimensions.py): below it, research abstains. */
export const RESEARCH_EMBEDDING_WIDTH = 1024;

/**
 * True when the doctor reports a known width under the research boundary.
 * An unknown width (null) or an old server (field absent) never warns —
 * the honest-degraded rule: unknown is not "below the width".
 */
export function dimsBelowResearchWidth(embedding: DoctorResult["embedding"]): boolean {
  return (
    embedding !== undefined &&
    embedding.dimensions !== null &&
    embedding.dimensions < RESEARCH_EMBEDDING_WIDTH
  );
}

// The server's probe enum words (ok/warn/fail/...) never render raw:
// each maps to one plain word; anything unknown reads as not checked.
const STATE_WORDS: Record<string, string> = {
  ok: strings.setupStateOk,
  warn: strings.setupStateWarn,
  fail: strings.setupStateFail,
  info: strings.setupStateInfo,
};

/** One plain word for a server probe status. */
export function stateWord(status: string): string {
  return STATE_WORDS[status] ?? strings.setupStateNotChecked;
}

/** The capability block when the payload carries a readable one. */
export function capabilityOf(result: DoctorResult): CapabilityBlock | null {
  const cap: unknown = result.capability;
  if (typeof cap !== "object" || cap === null) return null;
  const inner = cap as Record<string, unknown>;
  const ollama: unknown = inner.ollama;
  if (typeof ollama !== "object" || ollama === null) return null;
  const outer = ollama as Record<string, unknown>;
  const classes: unknown = outer.classes;
  if (typeof classes !== "object" || classes === null) return null;
  const c = classes as Record<string, unknown>;
  const reachable = outer.reachable;
  if (typeof reachable !== "boolean") return null;
  if (
    typeof c.embed !== "boolean" ||
    typeof c.generate !== "boolean" ||
    typeof c.rerank !== "boolean"
  ) {
    return null;
  }
  return {
    ollama: {
      reachable,
      classes: { embed: c.embed, generate: c.generate, rerank: c.rerank },
    },
    generated_at: typeof inner.generated_at === "string" ? inner.generated_at : "",
  };
}

/**
 * The per-class rows in the pinned order, each with its plain label and
 * a working/missing word. The class names (embed/generate/rerank) are
 * the server's pinned key set, so the rows mirror the block exactly.
 */
export interface CapabilityRow {
  key: "embed" | "generate" | "rerank";
  label: string;
  present: boolean;
}

export function capabilityRows(block: CapabilityBlock): CapabilityRow[] {
  return [
    { key: "embed", label: strings.setupCapabilityEmbed, present: block.ollama.classes.embed },
    { key: "generate", label: strings.setupCapabilityGenerate, present: block.ollama.classes.generate },
    { key: "rerank", label: strings.setupCapabilityRerank, present: block.ollama.classes.rerank },
  ];
}

/** The one honest summary sentence for the class set. */
export function capabilitySummary(block: CapabilityBlock): { kind: "ok" | "warn"; text: string } {
  const c = block.ollama.classes;
  if (c.embed && c.generate && c.rerank) {
    return { kind: "ok", text: strings.setupCapabilityAllOk };
  }
  const missing: string[] = [];
  if (!c.embed) missing.push(strings.setupCapabilityEmbedMissing);
  if (!c.generate) missing.push(strings.setupCapabilityGenerateMissing);
  if (!c.rerank) missing.push(strings.setupCapabilityRerankMissing);
  return { kind: "warn", text: missing.join(" ") };
}
