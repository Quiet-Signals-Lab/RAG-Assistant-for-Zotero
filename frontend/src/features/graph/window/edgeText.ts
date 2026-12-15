// What the map says about a line and a dot. Pure: the node check runs it.
import { groupLabel } from "../logic.ts";
import { THING_KINDS } from "../things.ts";
import { aboutLine, similarEdgeText } from "../aspects.ts";

export interface LinkKind { kind: string; label: string; on: boolean; text: (detail: string) => string }
export interface ReasonLike { kind: string; direction?: "out" | "in" | null; detail?: string | null; aspect?: string | null }

export const LINK_KINDS: LinkKind[] = [
  { kind: "cites", label: "Cites, cited by", on: true, text: () => "" },
  { kind: "similar", label: "Similar passages", on: true, text: () => "similar passages" },
  { kind: "tag", label: "Your tags", on: false, text: (d) => `tag: ${d}` },
  { kind: "collection", label: "Your collections", on: false, text: (d) => `collection: ${d}` },
  { kind: "related", label: "Related in Zotero", on: false, text: () => "related in Zotero" },
  { kind: "author", label: "Same authors", on: false, text: (d) => `author: ${d}` },
  ...THING_KINDS.map((kind) => ({ kind, label: groupLabel(kind), on: false, text: (d: string) => `${kind}: ${d}` })),
];

export const TEXT_PX = 12;
export const HIDE_EDGE_TEXT_BELOW = 0.6;
const TEXT_MAX = 32;
const LABEL_TITLE_MAX = 25;

const cut = (text: string, max: number) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);

export function reasonText(r: ReasonLike): string {
  const detail = r.detail ?? "";
  const known = LINK_KINDS.find((k) => k.kind === r.kind);
  // an unlisted kind (a later backend plan's) still gets words
  const text = known ? known.text(detail) : detail ? `${r.kind}: ${detail}` : r.kind;
  return cut(text, TEXT_MAX);
}

function place(kind: string): number {
  const i = LINK_KINDS.findIndex((k) => k.kind === kind);
  return i < 0 ? LINK_KINDS.length : i;
}

export function edgeText(reasons: ReasonLike[]): string {
  const similar = reasons.filter((r) => r.kind === "similar");
  // all similar reasons become one; `place` sorts it among the kinds
  const merged = similar.length ? [...reasons.filter((r) => r.kind !== "similar"), { kind: "similar", detail: similarEdgeText(similar) }] : reasons;
  const texts = [...merged].sort((a, b) => place(a.kind) - place(b.kind)).map((r) => (r.kind === "similar" ? cut(r.detail ?? "", TEXT_MAX) : reasonText(r)));
  const unique = texts.filter((t, i) => t !== "" && texts.indexOf(t) === i);
  const rest = unique.length - 2;
  return [...unique.slice(0, 2), ...(rest > 0 ? [`+${rest}`] : [])].join(" · ");
}

export function arrows(reasons: ReasonLike[]): { toA: boolean; toB: boolean } {
  const cites = reasons.filter((r) => r.kind === "cites");
  return { toB: cites.some((r) => r.direction === "out"), toA: cites.some((r) => r.direction === "in") };
}

export function linkLine(reasons: ReasonLike[], selectedIsA: boolean): string {
  const { toA, toB } = arrows(reasons);
  const cited = selectedIsA ? toB : toA;
  const citesThis = selectedIsA ? toA : toB;
  return [...(cited ? ["cited"] : []), ...(citesThis ? ["cites this"] : []), edgeText(reasons)].filter(Boolean).join(" · ");
}

export function reasonLine(r: ReasonLike, aLabel: string, bLabel: string): string {
  if (r.kind === "cites") return r.direction === "in" ? `${bLabel} cites ${aLabel}` : r.direction === "out" ? `${aLabel} cites ${bLabel}` : "citation";
  return r.kind === "similar" && r.aspect ? `${reasonText(r)} · ${aboutLine([r])}` : reasonText(r);
}

export function nodeLabel(p: { title: string; year: number | null; authors: string[] }): string {
  if (p.authors.length === 0) {
    if (p.title.length <= LABEL_TITLE_MAX) return p.title;
    const head = p.title.slice(0, LABEL_TITLE_MAX);
    const space = head.lastIndexOf(" ");
    return `${(space > 0 ? head.slice(0, space) : head).trimEnd()}…`;
  }
  const surname = p.authors[0].split(",")[0].trim();
  return p.year === null ? surname : `${surname} ${p.year}`;
}

export const nodeSize = (links: number) => 14 + 2 * Math.min(links, 8);

// 12 screen pixels when zoomed out; grows with the map when zoomed in.
export const textSize = (zoom: number) => TEXT_PX / Math.min(zoom, 1);
export const edgeTextShown = (zoom: number) => zoom >= HIDE_EDGE_TEXT_BELOW;
