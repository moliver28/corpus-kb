import { Card } from "antd";
import { strings } from "../strings";
import { excludedCount, excludedReasons } from "../api/degraded";
import type { OpResult } from "../api/types";
import JsonViewer from "./JsonViewer";
import StatusBanner from "./StatusBanner";

// Honest-envelope statuses that must never read as a completed run.
const NOT_SUCCESS: ReadonlySet<string> = new Set(["disabled", "skipped"]);

/** Map the envelope status word to one plain headline (jargon defense). */
function headline(status: string): string {
  switch (status) {
    case "":
      // A status-less artifact (e.g. the governance report) is not a
      // completed op — never claim "Done" for it.
      return strings.receiptEmpty;
    case "empty":
      return strings.receiptEmpty;
    case "degraded":
      return strings.receiptDegraded;
    case "partial":
      return strings.receiptPartial;
    case "abstained":
      return strings.receiptAbstained;
    default:
      if (NOT_SUCCESS.has(status)) {
        return strings.receiptNotSuccess;
      }
      return strings.receiptDone;
  }
}

/** The receipt for a finished op: plain headline, notes, raw answer hidden. */
export default function ReceiptCard({ result }: { result: OpResult }) {
  const message = result.message;
  const data =
    typeof result.data === "object" && result.data !== null
      ? (result.data as Record<string, unknown>)
      : {};
  const note = NOT_SUCCESS.has(result.status);
  const reason =
    typeof data.reason === "string" && data.reason !== ""
      ? data.reason
      : message;
  const remedy =
    typeof data.remedy === "string" && data.remedy !== ""
      ? data.remedy
      : result.remediation;
  // Ingestion facts the pipeline attaches when they ran (both optional in
  // the envelope): the validation summary and the MinHash dedup drops.
  const validation =
    typeof data.validation === "object" && data.validation !== null
      ? (data.validation as Record<string, unknown>)
      : null;
  const problemCount =
    validation !== null && typeof validation.problem_count === "number"
      ? validation.problem_count
      : null;
  const dedupDropped = Array.isArray(data.dedup_dropped)
    ? data.dedup_dropped.length
    : 0;
  // The W8 degraded note (research batch + cycle receipts): the honest
  // count of files that sat out of the vectors, plus its reason words.
  const degradedExcluded =
    typeof data.degraded_excluded === "object" && data.degraded_excluded !== null
      ? (data.degraded_excluded as { count: unknown; reasons: unknown })
      : null;
  const excluded = excludedCount(degradedExcluded);
  const reasons = excludedReasons(degradedExcluded);
  return (
    <Card title={headline(result.status)} size="small">
      {result.status === "degraded" && (
        <StatusBanner kind="warn">{strings.receiptDegraded}</StatusBanner>
      )}
      {excluded > 0 && (
        <StatusBanner kind="warn">
          {strings.receiptDegradedExcluded.replace("{count}", String(excluded))}
        </StatusBanner>
      )}
      {reasons.map((reason) => (
        <StatusBanner kind="warn" key={reason}>
          {strings.askReasonLabel}
          {reason}
        </StatusBanner>
      ))}
      {validation !== null && problemCount !== null && (
        <StatusBanner kind={problemCount === 0 ? "ok" : "warn"}>
          <strong>{strings.receiptValidationLabel}: </strong>
          {problemCount === 0
            ? strings.receiptValidationOk
            : strings.receiptValidationFindings.replace(
                "{n}",
                String(problemCount),
              )}
        </StatusBanner>
      )}
      {dedupDropped > 0 && (
        <StatusBanner kind="info">
          {strings.receiptDedupDropped.replace("{n}", String(dedupDropped))}
        </StatusBanner>
      )}
      {note && (
        <>
          <StatusBanner kind="warn">
            {reason !== "" ? reason : strings.receiptNotSuccess}
          </StatusBanner>
          {remedy !== "" && (
            <StatusBanner kind="info">
              <strong>{strings.remediationLabel}: </strong>
              {remedy}
            </StatusBanner>
          )}
        </>
      )}
      {message !== "" && !note && <p>{message}</p>}
      <JsonViewer value={result.data} />
    </Card>
  );
}
