// How a map loads, which papers a filter hides, and keyboard moves. Pure: only types are imported.
import type { MapRequest } from "../../../api/graph.ts";
import type { Point } from "./layouts.ts";
import type { Attribute } from "./colourTags.ts";
import { LINK_KINDS } from "./edgeText.ts";

export interface MapSettings { kinds: string[]; year_from: number | null; year_to: number | null; collection: string | null }
export type Selection = { paper: string } | { link: [string, string] } | null;
export type GetMap<M> = (body: MapRequest) => Promise<M>;
export type Kept = Record<string, { at: number; positions: Record<string, Point> }>;

export const defaultSettings = (): MapSettings => ({ kinds: LINK_KINDS.filter((k) => k.on).map((k) => k.kind), year_from: null, year_to: null, collection: null });

/** MapRequest has no nulls, so a setting that is not set is left out. */
export function mapBody(item_ids: string[], settings: MapSettings, expand?: string): MapRequest {
  const { kinds, year_from, year_to, collection } = settings;
  return {
    item_ids, kinds,
    ...(year_from === null ? {} : { year_from }),
    ...(year_to === null ? {} : { year_to }),
    ...(collection === null ? {} : { collection }),
    ...(expand === undefined ? {} : { expand }),
  };
}

type WithPapers = { papers: { item_id: string }[]; missing?: number };

/** An expansion asks for the papers already shown, so the server has nothing missing to count; the count from the first load stays. */
export const expandMap = async <M extends WithPapers>(getMap: GetMap<M>, map: M, itemId: string, settings: MapSettings): Promise<M> => {
  const next = await getMap(mapBody(map.papers.map((p) => p.item_id), settings, itemId));
  return { ...next, missing: map.missing ?? 0 };
};

/** Papers a list named that the connection store has not got yet. */
export const droppedLine = (n: number): string =>
  n > 0 ? `${n} ${n === 1 ? "paper" : "papers"} could not be shown: ${n === 1 ? "it is" : "they are"} not in the connection store yet.` : "";

export async function loadMap<M extends WithPapers>(getMap: GetMap<M>, base: string[], expanded: string[], settings: MapSettings): Promise<M> {
  let map = await getMap(mapBody(base, settings));
  for (const id of expanded) {
    if (map.papers.some((p) => p.item_id === id)) map = await expandMap(getMap, map, id, settings);
  }
  return map;
}

export function hiddenPapers(papers: { item_id: string; year: number | null; attributes: Attribute[] }[], settings: MapSettings, keep: string | null): string[] {
  const { year_from, year_to, collection } = settings;
  const ranged = year_from !== null || year_to !== null;
  return papers
    .filter((p) => p.item_id !== keep)
    .filter((p) => {
      const outside = ranged && (p.year === null || (year_from !== null && p.year < year_from) || (year_to !== null && p.year > year_to));
      const elsewhere = collection !== null && !p.attributes.some((a) => a.kind === "collection" && a.name === collection);
      return outside || elsewhere;
    })
    .map((p) => p.item_id);
}

/** Turn a kind on or off. The last one on stays on: a map with no lines has nothing to show. */
export function toggleKind(kinds: string[], kind: string): string[] {
  if (!kinds.includes(kind)) return LINK_KINDS.map((k) => k.kind).filter((k) => k === kind || kinds.includes(k));
  return kinds.length > 1 ? kinds.filter((k) => k !== kind) : kinds;
}

/** Lines of one kind among the papers that are shown. */
export function countLinks(links: { a: string; b: string; reasons: { kind: string }[] }[], hidden: string[], kind: string): number {
  return links.filter((l) => !hidden.includes(l.a) && !hidden.includes(l.b) && l.reasons.some((r) => r.kind === kind)).length;
}

/** Papers shown that carry an attribute. */
export const countPapers = (papers: { item_id: string; attributes: Attribute[] }[], hidden: string[], tag: Attribute): number =>
  papers.filter((p) => !hidden.includes(p.item_id) && p.attributes.some((a) => a.kind === tag.kind && a.name === tag.name)).length;

/** A year typed in a field: null when it is empty, undefined when it is not a year, otherwise kept within the span the map has seen. A value at the span's own edge on the open side ("From" the first year, "To" the last) is no limit, so papers with no year stay. */
export function parseYear(text: string, years: [number, number] | null, side: "from" | "to"): number | null | undefined {
  const t = text.trim();
  if (t === "") return null;
  if (!/^\d{1,4}$/.test(t)) return undefined;
  const n = Number(t);
  if (!years) return n;
  const kept = Math.min(Math.max(n, years[0]), years[1]);
  return kept === years[side === "from" ? 0 : 1] ? null : kept;
}

/**
 * A typed request's answer, applied to the settings as they are now. Only the fields the answer changed from what was
 * submitted are taken from it: a change the reader made while the model ran stays. Returns `latest` itself when nothing differs.
 */
export function mergeReply(submitted: MapSettings, reply: MapSettings, latest: MapSettings): MapSettings {
  const changed = <K extends keyof MapSettings>(k: K) => (k === "kinds" ? submitted.kinds.join(",") !== reply.kinds.join(",") : submitted[k] !== reply[k]);
  const merged = { ...latest };
  const set = <K extends keyof MapSettings>(k: K) => { if (changed(k)) merged[k] = reply[k]; };
  set("kinds"); set("year_from"); set("year_to"); set("collection");
  const same = merged.kinds.join(",") === latest.kinds.join(",") && merged.year_from === latest.year_from && merged.year_to === latest.year_to && merged.collection === latest.collection;
  return same ? latest : merged;
}

/** The years and collection names seen on any load of one map, so narrowing never removes the way back. A different map starts afresh. */
export interface Seen { key: string; years: [number, number] | null; collections: string[] }
export function seenIn(prev: Seen, key: string, papers: { year: number | null; attributes: Attribute[] }[]): Seen {
  const before = prev.key === key ? prev : { key, years: null, collections: [] };
  const years = papers.flatMap((p) => (p.year === null ? [] : [p.year]));
  const all = [...(before.years ?? []), ...years];
  const names = papers.flatMap((p) => p.attributes.filter((a) => a.kind === "collection").map((a) => a.name));
  return {
    key,
    years: all.length ? [Math.min(...all), Math.max(...all)] : null,
    collections: [...new Set([...before.collections, ...names])].sort((a, b) => a.localeCompare(b)),
  };
}

/** The lines under the settings: how many connected papers the map leaves out, and how many the filters hide. */
export function countLines(onMap: number, total: number, limit: number, hidden: number): string[] {
  return [
    ...(total > onMap ? [`Showing ${onMap} of ${total} connected papers. A map holds ${limit} at most.`] : []),
    ...(hidden > 0 ? [`${hidden} hidden by the years or the collection.`] : []),
  ];
}

export function expandNote(before: number, after: number, limit: number): string {
  if (before >= limit) return `This map is full. A map holds ${limit} papers at most.`;
  if (after === before) return "No more connected papers to bring in for this one.";
  if (after >= limit) return `Brought in ${after - before}. The map is now full: it holds ${limit} papers at most.`;
  return "";
}

/** The nearest linked paper within 45 degrees of the arrow. y grows downward. */
export function neighbour(from: string, direction: "up" | "down" | "left" | "right", positions: Record<string, Point>, links: { a: string; b: string }[]): string | null {
  const here = positions[from];
  if (!here) return null;
  let best: string | null = null;
  let bestDistance = Infinity;
  for (const l of links) {
    const other = l.a === from ? l.b : l.b === from ? l.a : null;
    const at = other === null ? undefined : positions[other];
    if (other === null || !at) continue;
    const dx = at.x - here.x, dy = at.y - here.y;
    const along = direction === "right" ? dx : direction === "left" ? -dx : direction === "down" ? dy : -dy;
    const across = Math.abs(direction === "left" || direction === "right" ? dy : dx);
    const distance = Math.hypot(dx, dy);
    if (along > 0 && across <= along && distance < bestDistance) { best = other; bestDistance = distance; }
  }
  return best;
}

/** What a layout depends on. When it is unchanged the picture is not laid out again, so the reader's pan and zoom stay. */
export const layoutShape = (paperIds: string[], linkIds: string[], layout: string): string =>
  [layout, [...paperIds].sort().join(","), [...linkIds].sort().join(",")].join("|");

export function parseItems(search: string): string[] {
  const ids = (new URLSearchParams(search).get("items") ?? "").split(",").filter((s) => /^\d+$/.test(s));
  return [...new Set(ids)];
}

export function rememberPositions(kept: Kept, key: string, positions: Record<string, Point>, now: number, limit = 20): Kept {
  const newest = Object.entries({ ...kept, [key]: { at: now, positions } }).sort((x, y) => y[1].at - x[1].at).slice(0, limit);
  return Object.fromEntries(newest);
}
