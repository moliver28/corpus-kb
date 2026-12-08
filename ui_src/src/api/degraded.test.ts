import { describe, expect, it } from "vitest";
import { strings } from "../strings";
import { excludedCount, excludedReasons, reasonWord } from "./degraded";

/**
 * The shared degraded_excluded reader (W6): junk cells never inflate a
 * count, known server words map to their plain sentences, and an unknown
 * server word renders as "Other reason: <word>" — never raw jargon.
 */

describe("excludedCount", () => {
  it("reads a finite number", () => {
    expect(excludedCount({ count: 3, reasons: [] })).toBe(3);
  });

  it("answers 0 for junk, missing, and non-finite cells", () => {
    expect(excludedCount(null)).toBe(0);
    expect(excludedCount(undefined)).toBe(0);
    expect(excludedCount({ count: "x", reasons: [] })).toBe(0);
    expect(excludedCount({ count: NaN, reasons: [] })).toBe(0);
    expect(excludedCount({ count: Infinity, reasons: [] })).toBe(0);
  });
});

describe("excludedReasons", () => {
  it("maps the server reason words to their plain sentences", () => {
    expect(excludedReasons({ count: 0, reasons: ["no-embedder"] })).toEqual([
      strings.askReasonNoEmbedder,
    ]);
    expect(excludedReasons({ count: 0, reasons: ["research-embedder-abstains"] })).toEqual([
      strings.askReasonResearchAbstains,
    ]);
  });

  it("keeps the server order and drops junk cells", () => {
    expect(
      excludedReasons({ count: 0, reasons: ["no-embedder", 42, "vector-arm-error", null] }),
    ).toEqual([strings.askReasonNoEmbedder, strings.askReasonVectorArmError]);
  });

  it("answers [] for a missing reasons list", () => {
    expect(excludedReasons(undefined)).toEqual([]);
    expect(excludedReasons({ count: 1 })).toEqual([]);
  });

  it("renders an unknown server word as the honest other-reason line", () => {
    expect(excludedReasons({ count: 0, reasons: ["some-new-reason"] })).toEqual([
      strings.askReasonOther.replace("{reason}", "some-new-reason"),
    ]);
  });

  it("reasonWord maps one word directly", () => {
    expect(reasonWord("zero-query-embedding")).toBe(strings.askReasonZeroQuery);
    expect(reasonWord("unknown-word")).toBe(strings.askReasonOther.replace("{reason}", "unknown-word"));
  });
});
