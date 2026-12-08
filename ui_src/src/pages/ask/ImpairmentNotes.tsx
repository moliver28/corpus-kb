import StatusBanner from "../../components/StatusBanner";
import { excludedCount, excludedReasons, type DegradedExcludedBlock } from "../../api/degraded";
import { strings } from "../../strings";

/**
 * The honest impairment notes under any ask outcome: the excluded count
 * banner when rows sat out, then one plain sentence per impaired-arm
 * reason. A reason can stand alone — an impairment can be present with
 * count 0 — so the reasons render without the count banner too.
 */
export default function ImpairmentNotes({ excluded }: { excluded: DegradedExcludedBlock }) {
  const count = excludedCount(excluded);
  const reasons = excludedReasons(excluded);
  return (
    <>
      {count > 0 && (
        <StatusBanner kind="warn">
          {strings.askDegradedExcluded.replace("{count}", String(count))}
        </StatusBanner>
      )}
      {reasons.map((reason) => (
        <StatusBanner kind="warn" key={reason}>
          {strings.askReasonLabel}
          {reason}
        </StatusBanner>
      ))}
    </>
  );
}
