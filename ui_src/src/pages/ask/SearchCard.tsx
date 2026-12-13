import { Button, Card, Input, Table, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import type { ReactNode } from "react";
import { useState } from "react";
import ErrorPanel from "../../components/ErrorPanel";
import JsonViewer from "../../components/JsonViewer";
import StatusBanner from "../../components/StatusBanner";
import UnavailablePanel from "../../components/UnavailablePanel";
import { getOp } from "../../api/ops";
import { excludedCount, excludedReasons } from "../../api/degraded";
import { useOp } from "../../hooks/useOp";
import { strings } from "../../strings";
import { isSearchEnvelope, scoreText, type SearchRow } from "./shapes";

const COLUMNS: ColumnsType<SearchRow> = [
  { title: strings.askColumnSource, dataIndex: "source", key: "source" },
  { title: strings.askColumnText, dataIndex: "text", key: "text" },
  {
    title: strings.askColumnScore,
    key: "score",
    render: (_value: unknown, row: SearchRow) => scoreText(row.score),
  },
];

/**
 * The search tab: hybrid lexical + vector search through the one search
 * op, with the honest degraded-excluded count when an index is impaired.
 */
export default function SearchCard() {
  const [query, setQuery] = useState("");
  const [hint, setHint] = useState("");
  const search = useOp("search");

  async function run(): Promise<void> {
    if (query.trim() === "") {
      setHint(strings.askQueryRequired);
      return;
    }
    setHint("");
    search.reset();
    await search.run({ query: query.trim() });
  }

  let body: ReactNode = null;
  const result = search.result;
  if (result !== null) {
    if (result.kind === "unavailable") {
      body = <UnavailablePanel result={result} onRetry={() => void run()} />;
    } else if (result.ok && isSearchEnvelope(result.data)) {
      const env = result.data;
      const rows = env.result;
      const excluded = excludedCount(env.degraded_excluded);
      const reasons = excludedReasons(env.degraded_excluded);
      body = (
        <div className="ui-stack">
          {rows.length === 0 && <StatusBanner kind="warn">{strings.askSearchEmpty}</StatusBanner>}
          {excluded > 0 && (
            <StatusBanner kind="warn">
              {strings.askDegradedExcluded.replace("{count}", String(excluded))}
            </StatusBanner>
          )}
          {reasons.map((reason) => (
            <StatusBanner kind="warn" key={reason}>
              {strings.askReasonLabel}
              {reason}
            </StatusBanner>
          ))}
          <Table<SearchRow>
            size="small"
            rowKey="chunk_id"
            pagination={false}
            dataSource={rows}
            columns={COLUMNS}
          />
        </div>
      );
    } else if (result.ok) {
      body = (
        <div>
          <StatusBanner kind="warn">{strings.unreadableResponse}</StatusBanner>
          <JsonViewer value={result.data} />
        </div>
      );
    } else {
      body = <ErrorPanel result={result} onRetry={() => void run()} opId="search" />;
    }
  }

  return (
    <Card title={strings.askTabSearch}>
      {/* F7 puts similar and context search on this tab too; both routes
          exist server-side but have no manifest rows yet — the honest
          banners stand until the rows land (VerifyCard pattern). */}
      {getOp("search-similar") === undefined && (
        <StatusBanner kind="warn">{strings.askSearchSimilarNotWired}</StatusBanner>
      )}
      {getOp("search-context") === undefined && (
        <StatusBanner kind="warn">{strings.askSearchContextNotWired}</StatusBanner>
      )}
      <Typography.Paragraph type="secondary">
        {strings.askSearchQueryLabel}:
      </Typography.Paragraph>
      <div className="ui-actions">
        <Input
          className="ui-narrow"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={strings.askSearchQueryLabel}
          onPressEnter={() => void run()}
        />
        <Button type="primary" loading={search.running} onClick={() => void run()}>
          {strings.askSearchAction}
        </Button>
      </div>
      {hint !== "" && <StatusBanner kind="warn">{hint}</StatusBanner>}
      {body}
    </Card>
  );
}
