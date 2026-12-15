// Pure helpers for the Connections list. Run-time imports may only be pure .ts modules with a `.ts` extension: scripts/graph.check.mjs runs this with types stripped.
import { aboutLine } from "./aspects.ts";
import type { BuildStatus, CorrectionBody, ItemConnections, Paper, Reason, StepProgress } from "../../api/graph";
import type { Span } from "../../types/desk";

export interface ContextSeed { itemId: string; label: string; page: number | null; text: string }

const LABELS: Record<string, string> = {
  cites: "Cites, or is cited by", similar: "Similar passages", tag: "Same tag", collection: "Same collection",
  related: "Related in Zotero", author: "Same author", method: "Same method", works: "Cite the same works",
};
/** The groups that come from Zotero fields start closed. */
export const CLOSED_BY_DEFAULT: ReadonlySet<string> = new Set(["tag", "collection", "related", "author"]);

// People, places and periods merge by identical wording only: the same name, not necessarily the same one.
const NAMES: ReadonlySet<string> = new Set(["person", "place", "period"]);

export function groupLabel(kind: string): string {
  return LABELS[kind] ?? (NAMES.has(kind) ? `Same name (${kind})` : `Same ${kind}`);
}

/** "Woodcock & Graham (2020)", the format of shortCite in features/desk/cite.ts. */
export function paperLabel(paper: Pick<Paper, "authors" | "year" | "title">): string {
  const names = paper.authors.map((a) => a.split(", ")[0]);
  const who =
    names.length === 0 ? (paper.title || "Untitled") :
    names.length === 1 ? names[0] :
    names.length === 2 ? `${names[0]} & ${names[1]}` :
    `${names[0]} et al.`;
  return `${who} (${paper.year ?? "n.d."})`;
}

/** The other groups this paper is also listed in, in group order. */
export function alsoIn(connections: ItemConnections, itemId: string, kind: string): string[] {
  return connections.groups
    .filter((g) => g.kind !== kind && g.rows.some((r) => r.paper.item_id === itemId))
    .map((g) => g.kind);
}

const ALSO: Record<string, string> = {
  cites: "a citation", similar: "similar passages", tag: "a tag", collection: "a collection",
  related: "related in Zotero", author: "an author", works: "the same works cited",
};

export function rowLine(kind: string, reasons: Reason[], also: string[]): string {
  let line: string;
  if (kind === "cites") {
    const out = reasons.some((r) => r.direction === "out");
    const inn = reasons.some((r) => r.direction === "in");
    line = out && inn ? "they cite each other" : inn ? "it cites this paper" : out ? "this paper cites it" : "citation";
  } else if (kind === "similar") {
    const about = aboutLine(reasons);
    line = `${reasons.length} similar passage${reasons.length === 1 ? "" : "s"}${about ? ` · ${about}` : ""}`;
  } else if (kind === "related") {
    line = "related in Zotero";
  } else if (kind === "works") {
    // a row of six titles ran as one wall of text in the list (2026-12-14); the reasons' order is stable, so the same three show
    const more = reasons.length - 3;
    line = `cite the same works: ${reasons.slice(0, 3).map((r) => r.detail).join("; ")}${more > 0 ? ` and ${more} more` : ""}`;
  } else {
    line = `${kind}: ${reasons.map((r) => r.detail).join(", ")}`;
  }
  return also.length ? `${line} · also ${also.map((k) => ALSO[k] ?? `the same ${k}`).join(", ")}` : line;
}

/** Every connected paper once, in the order first listed. */
export function connectedIds(connections: ItemConnections): string[] {
  const ids = new Set<string>();
  for (const g of connections.groups) for (const r of g.rows) ids.add(r.paper.item_id);
  return [...ids];
}

const STOP = new Set(("about also among been between both each from have however into more most only other over " +
  "some such than that their them then there these they this those under used using were what when where which while with would").split(" "));

function words(text: string): { start: number; end: number; key: string }[] {
  return [...text.matchAll(/[\p{L}\p{N}]+/gu)]
    .filter((m) => m[0].length >= 4 && !STOP.has(m[0].toLocaleLowerCase()))
    .map((m) => ({ start: m.index, end: m.index + m[0].length, key: m[0].toLocaleLowerCase() }));
}

// shortcut: exact words only, no stemming; use the backend's spans if it ever sends them
export function sharedWords(a: string, b: string): [Span[], Span[]] {
  const wa = words(a);
  const wb = words(b);
  const keysA = new Set(wa.map((w) => w.key));
  const keysB = new Set(wb.map((w) => w.key));
  const spans = (text: string, ws: typeof wa, other: Set<string>): Span[] => {
    const out: Span[] = [];
    for (const w of ws) {
      if (!other.has(w.key)) continue;
      const last = out[out.length - 1];
      if (last && /^[ -]+$/.test(text.slice(last[1], w.start))) last[1] = w.end;
      else out.push([w.start, w.end]);
    }
    return out;
  };
  return [spans(a, wa, keysB), spans(b, wb, keysA)];
}

/** The grouping row's one button while a regroup runs: Stop grouping, then "Stopping…" until it has ended. */
export function stopLabel(stopping: boolean): string {
  return stopping ? "Stopping…" : "Stop grouping";
}

export function stepLine(step: StepProgress | undefined, running: boolean): { state: "done" | "working" | "waiting"; text: string; percent: number } {
  if (!step || step.total === 0) return { state: "waiting", text: "not started", percent: 0 };
  if (step.done >= step.total) return { state: "done", text: "done", percent: 100 };
  const n = (x: number) => x.toLocaleString("en-US");
  const percent = Math.floor((100 * step.done) / step.total);
  const of = `${n(step.done)} of ${n(step.total)}`;
  return running ? { state: "working", text: of, percent } : { state: "waiting", text: `${of} · ${n(step.total - step.done)} left`, percent };
}

/** The line under the online switch. A total of 0 means nothing to look up, not work waiting. */
export function onlineLine(step: StepProgress | undefined): string {
  if (!step || step.total === 0) return "No paper has a DOI to look up yet.";
  const n = (x: number) => x.toLocaleString("en-US");
  return `Looked up ${n(step.done)} of ${n(step.total)} papers that have a DOI.`;
}

const finished = (step: StepProgress | undefined) => !!step && step.total > 0 && step.done >= step.total;

// A paper whose PDF is missing never marks citations done, so once the build stops only `similar` (always marked) says whether it ran.
const complete = (status: BuildStatus) => (status.running ? finished(status.steps.citations) && finished(status.steps.similar) : finished(status.steps.similar));

export function citationsPending(status: BuildStatus | null): boolean {
  return !!status && !(status.running ? finished(status.steps.citations) : finished(status.steps.similar));
}

/** Said whenever citations or similar passages are unfinished, with rows or without. Empty when both are done or the status is unknown. */
export function unfinishedLine(status: BuildStatus | null): string {
  if (!status || complete(status)) return "";
  if (status.running) {
    const behind = [status.steps.citations, status.steps.similar].filter((s): s is StepProgress => !!s && s.total > 0 && s.done < s.total)
      .sort((x, y) => x.done - y.done)[0];
    const of = behind ? ` (${behind.done.toLocaleString("en-US")} of ${behind.total.toLocaleString("en-US")} papers)` : "";
    return `Connections are still being worked out${of}. This list fills in as they finish.`;
  }
  return "Connections have not been worked out for every paper yet. Start them in Library, under Connections.";
}

/** Why the list is empty. */
export function emptyLine(status: BuildStatus | null, failed: boolean): string {
  return unfinishedLine(status) || (failed ? "" : "No connected papers found for this one.");
}

/** The Cites group's line when it has no rows. Nothing is claimed absent while citations are unfinished or the status is unknown. */
export function noCitesLine(status: BuildStatus | null | undefined): string {
  if (status === undefined) return "";
  return citationsPending(status) ? "Not worked out yet." : "None found in your library yet.";
}

/** The event that tells every mounted list and Library that a correction was added or undone. */
export const CORRECTIONS_CHANGED = "graph:corrections";

/** Null without both Zotero keys: the backend cannot hide a pair it cannot name. */
export function notConnected(self: Paper, other: Paper, kind: string, wordings?: { a_wording?: string; b_wording?: string }): Extract<CorrectionBody, { kind: "not_connected" }> | null {
  if (!self.item_key || !other.item_key) return null;
  const body = { kind: "not_connected" as const, a_key: self.item_key, b_key: other.item_key, link: kind, a_label: paperLabel(self), b_label: paperLabel(other) };
  // a shared thing names both wordings, so only that one is hidden for the pair; one alone would be ignored
  return wordings?.a_wording && wordings.b_wording ? { ...body, a_wording: wordings.a_wording, b_wording: wordings.b_wording } : body;
}

/** One entry per connected paper; the passage is the one from that paper itself (a reason's `b`). */
export function contextEntries(connections: ItemConnections, only?: string): ContextSeed[] {
  const ids = only === undefined ? connectedIds(connections) : connectedIds(connections).filter((id) => id === only);
  return ids.map((itemId) => {
    const rows = connections.groups.flatMap((g) => g.rows).filter((r) => r.paper.item_id === itemId);
    const passage = rows.flatMap((r) => r.reasons).find((r) => r.b)?.b ?? null;
    return { itemId, label: paperLabel(rows[0].paper), page: passage?.page ?? null, text: passage?.text ?? "" };
  });
}

/** An empty set is no limit at all, so it is never sent as one. */
export function withinIds(within: { itemIds: string[] } | null): string[] | undefined {
  return within && within.itemIds.length ? within.itemIds : undefined;
}

/** What "Add connected papers to context" did: only the papers that were not already there are counted. */
export function contextLine(added: number, total: number): string {
  const papers = (n: number) => `${n} connected ${n === 1 ? "paper" : "papers"}`;
  if (added === 0) return total === 1 ? "That paper was already in the RAG Chat context." : `All ${total} connected papers were already in the RAG Chat context.`;
  const left = total - added;
  return `Added ${papers(added)} to the RAG Chat context.` + (left ? ` ${left} ${left === 1 ? "was" : "were"} already there.` : "");
}

/** shortcut: mirrors GraphService.MAP_LIMIT so the main window can say it before the map exists; the map window itself reads `limit` from its response. Upgrade if the backend ever sends the limit earlier. */
export const MAP_LIMIT = 60;

/** What opening a map from this many papers will show, or "" when all of them fit. */
export function mapOpenLine(count: number): string {
  return count > MAP_LIMIT ? `A map holds ${MAP_LIMIT} papers: opening the first ${MAP_LIMIT} of ${count}.` : "";
}

/** The count spoken when a load finishes. */
export function loadedLine(count: number): string {
  return `${count} connected ${count === 1 ? "paper" : "papers"}.`;
}
