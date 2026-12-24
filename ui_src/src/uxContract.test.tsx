import { afterEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import App from "./App";
import { strings } from "./strings";
import expected from "../../tests/fixtures/ux_lock/ui.json";

/**
 * UX contract lock (issue #663): one DOM/state snapshot of every SPA
 * stage in its deterministic unavailable state. The fetch stub answers
 * 503 database_unavailable for every call, so no server is needed and
 * the rendered DOM is stable across runners. Pixel screenshots are not
 * used: this is the semantic DOM tree plus the full string table.
 */

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

type UiNode = {
  tag: string;
  attrs?: Record<string, string>;
  text?: string;
  children?: UiNode[];
};

type UiSnapshot = {
  schema: string;
  stages: { key: string; path: string; dom: UiNode }[];
  strings: Record<string, string>;
};

const KEEP_ATTRS = [
  "role",
  "aria-label",
  "aria-pressed",
  "aria-expanded",
  "aria-checked",
  "aria-selected",
  "type",
  "placeholder",
  "disabled",
  "checked",
  "href",
  "title",
  "alt",
  "colspan",
];

const STAGES: { key: string; title: string }[] = [
  { key: "setup", title: strings.setupTitle },
  { key: "ingest", title: strings.ingestTitle },
  { key: "review", title: strings.reviewTitle },
  { key: "scale", title: strings.scaleTitle },
  { key: "ask", title: strings.askTitle },
  { key: "analyze", title: strings.analyzeTitle },
  { key: "codebook", title: strings.codebookTitle },
  { key: "release", title: strings.releaseTitle },
];

/** Serialize one element into the semantic DOM tree (no volatile ids). */
function toNode(element: Element): UiNode {
  const tag = element.tagName.toLowerCase();
  const attrs: Record<string, string> = {};
  for (const name of KEEP_ATTRS) {
    const value = element.getAttribute(name);
    if (value !== null) {
      attrs[name] = value;
    }
  }
  const children: UiNode[] = [];
  let directText = "";
  for (const child of Array.from(element.childNodes)) {
    if (child.nodeType === Node.TEXT_NODE) {
      directText += child.textContent ?? "";
    } else if (child instanceof Element) {
      if (["script", "style", "svg", "path"].includes(child.tagName.toLowerCase())) {
        continue;
      }
      children.push(toNode(child));
    }
  }
  const text = directText.replace(/\s+/g, " ").trim();
  const hasAttrs = Object.keys(attrs).length > 0;
  if (!hasAttrs && text === "" && children.length === 1) {
    return children[0];
  }
  const node: UiNode = { tag };
  if (hasAttrs) node.attrs = attrs;
  if (text !== "") node.text = text;
  if (children.length > 0) node.children = children;
  return node;
}

async function snapshotStage(key: string, title: string): Promise<UiNode> {
  window.location.hash = `#/${key}`;
  vi.stubGlobal("fetch", () =>
    Promise.resolve({
      status: 503,
      text: async () =>
        JSON.stringify({
          status: "error",
          error: "ux-lock probe",
          error_type: "database_unavailable",
        }),
    }),
  );
  const client = new QueryClient();
  const { container } = render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  );
  await waitFor(
    () => {
      expect(screen.queryAllByText(title).length).toBeGreaterThan(0);
      expect(container.querySelector(".ant-skeleton")).toBeNull();
      expect(container.querySelector(".ant-spin")).toBeNull();
    },
    { timeout: 15_000 },
  );
  const root = container.firstElementChild;
  if (root === null) {
    throw new Error(`stage ${key} rendered no DOM`);
  }
  return toNode(root);
}

describe("UX contract lock", () => {
  it("matches the committed DOM/state snapshot", async () => {
    const stages = [];
    for (const stage of STAGES) {
      const dom = await snapshotStage(stage.key, stage.title);
      stages.push({ key: stage.key, path: `#/${stage.key}`, dom });
      cleanup();
    }
    const actual: UiSnapshot = {
      schema: "ux-lock.ui.v1",
      stages,
      strings: { ...strings } as Record<string, string>,
    };
    if (import.meta.env.VITE_UX_LOCK_EMIT === "1") {
      console.log(`UX_LOCK_UI_JSON:${JSON.stringify(actual)}`);
      return;
    }
    expect(actual).toEqual(expected);
  }, 120_000);
});
