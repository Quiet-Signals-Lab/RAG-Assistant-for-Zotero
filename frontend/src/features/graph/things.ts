// Shared things: labels, ids and the bodies of the corrections a reader makes. Pure; runtime imports are `.ts` modules only.
import { groupLabel, paperLabel } from "./logic.ts";
import { COLUMNS } from "./aspects.ts";
import { ATTRIBUTE_KINDS } from "./window/colourTags.ts";
import type { Correction, CorrectionBody, MentionRef, ThingChip, ThingPage, ThingRow } from "../../api/graph";

export const THING_KINDS: readonly string[] = ["method", "problem", "dataset", "measure", "software", "source", "person", "place", "period"];

type Group = "methods" | "data" | "sources";
/** The reader's "Look for" setting: which kinds of thing the build finds. Sources, people, places and periods start off. */
export const LOOK_FOR: { key: Group; label: string; on: boolean }[] = [
  { key: "methods", label: "Methods and problems", on: true },
  { key: "data", label: "Datasets, measures, software", on: true },
  { key: "sources", label: "Sources, archives, people, places, periods", on: false },
];

/** All three groups, always: the backend resets any group left out to its default. */
export function lookFor(setting?: Partial<Record<Group, boolean>>): Record<Group, boolean> {
  return { methods: setting?.methods ?? true, data: setting?.data ?? true, sources: setting?.sources ?? false };
}

const GROUP_KINDS: Record<Group, string[]> = { methods: ["method", "problem"], data: ["dataset", "measure", "software"], sources: ["source", "person", "place", "period"] };

/** Compare's thing columns, one per kind whose Look for group is on. `thing:` keeps them apart from the aspect columns of the same name. */
export function thingColumns(setting?: Partial<Record<Group, boolean>>): { id: string; label: string }[] {
  const on = lookFor(setting);
  const kinds = (Object.keys(GROUP_KINDS) as Group[]).filter((g) => on[g]).flatMap((g) => GROUP_KINDS[g]);
  return kinds.map((k) => ({ id: `thing:${k}`, label: `Shared ${(ATTRIBUTE_KINDS.find((a) => a.kind === k)?.label ?? kindLabel(k)).toLowerCase()}` }));
}

/** Every column Compare can show: the aspects, then the shared things. */
export const compareColumns = (setting?: Partial<Record<Group, boolean>>) => [...COLUMNS, ...thingColumns(setting)];

/** The picked columns that are still offered; none left (a Look for group was turned off) falls back to the aspects, never to an empty request. */
export function shownColumns(picked: string[], setting?: Partial<Record<Group, boolean>>) {
  const some = compareColumns(setting).filter((c) => picked.includes(c.id));
  return some.length ? some : COLUMNS;
}

/** The picked ids after a click on `id`, worked out from what the menu shows. The last shown column stays. */
export function toggledColumns(picked: string[], id: string, setting?: Partial<Record<Group, boolean>>): string[] {
  const shown = shownColumns(picked, setting).map((c) => c.id);
  const next = shown.includes(id) ? shown.filter((x) => x !== id) : compareColumns(setting).map((c) => c.id).filter((x) => x === id || shown.includes(x));
  return next.length ? next : shown;
}

// People, places and periods are matched by name alone, so the words say "name", never "person".
const isName = (kind: string) => kind === "person" || kind === "place" || kind === "period";

export const kindLabel = (kind: string) => kind.charAt(0).toUpperCase() + kind.slice(1);
export const chipLabel = (chip: ThingChip) => `${kindLabel(chip.kind)}: ${chip.name}, in ${chip.papers} papers`;
export const roleLabel = (role: string) => ({ uses: "uses it", compares: "compares against it", mentions: "mentions it" })[role] ?? role;
export const reviewQuestion = (kind: string) => `Do these two passages ${isName(kind) ? "give the same name" : `name the same ${kind}`}?`;
export const notThisLabel = (kind: string) => `Not this ${isName(kind) ? "name" : kind}`;

export const idOf = (ref: MentionRef) => `${ref.kind}:${ref.item_key}:${ref.wording}`;

/** The wording may hold colons; only the first two split. */
export function refFromId(id: string): MentionRef | null {
  const i = id.indexOf(":");
  const j = id.indexOf(":", i + 1);
  if (i < 0 || j < 0) return null;
  const [kind, item_key, wording] = [id.slice(0, i), id.slice(i + 1, j), id.slice(j + 1)];
  return THING_KINDS.includes(kind) && item_key && wording ? { item_key, kind, wording } : null;
}

export function mergeBody(page: ThingPage, other: { id: string; name: string }): CorrectionBody | null {
  const [a, b] = [page.papers[0]?.mention, refFromId(other.id)];
  return a && b ? { kind: "same", a: [a], b: [b], a_label: page.name, b_label: other.name } : null;
}

/** Mirrors the backend's cap on a page's refs: a correction names at most this many mentions on a side. */
const REFS_MAX = 500;

/** Moves every mention with `wording` out of the thing. Null when either side would be empty, partial or over the cap. */
export function splitOffBody(page: ThingPage, wording: string): CorrectionBody | null {
  const mine = page.wordings.find((w) => w.wording === wording);
  const others = page.wordings.filter((w) => w.wording !== wording);
  const restCount = others.reduce((n, w) => n + w.count, page.named_count);
  const rest = [...others.flatMap((w) => w.refs), ...page.named_refs];
  // refs are cut at the cap, so a count above their length means a side would be partial; within the cap every ref is present
  if (!mine || mine.refs.length === 0 || mine.count > mine.refs.length || restCount === 0 || restCount > REFS_MAX || rest.length !== restCount) return null;
  return { kind: "different", a: mine.refs, b: rest, a_label: mine.surface, b_label: page.name };
}

/** The wording that names the thing is not in `wordings`, so it counts on top of them. */
export const wordingCount = (page: ThingPage) => page.wordings.length + (page.named_count > 0 ? 1 : 0);

export function notThisBody(page: ThingPage, row: ThingRow): CorrectionBody {
  return { kind: "not_this", mention: row.mention, label: `${row.surface} in ${paperLabel(row.paper)}` };
}

const NAME_MAX = 120;

export function renameBody(page: ThingPage, name: string): CorrectionBody | null {
  const clean = name.trim();
  const mention = page.papers[0]?.mention;
  return mention && clean && clean.length <= NAME_MAX && clean !== page.name ? { kind: "rename", mention, name: clean, label: page.name } : null;
}

/** The page to show after `removed` mentions leave this thing: itself if its own mention stays, else a mention that stays. */
export function nextId(page: ThingPage, removed: MentionRef[]): string | null {
  const gone = new Set(removed.map(idOf));
  if (!gone.has(page.id)) return page.id;
  const left = page.papers.find((r) => !gone.has(idOf(r.mention)));
  return left ? idOf(left.mention) : null;
}

/** One line for "Your corrections". A hidden connection keeps CorrectionsList's own line, so it is "" here. */
export function correctionLine(c: Correction): string {
  if (c.kind === "not_connected") return "";
  if (c.kind === "not_this") return `${notThisLabel(c.mention.kind)}: ${c.label ?? c.mention.wording}`;
  if (c.kind === "rename") return `Renamed “${c.label ?? c.mention.wording}” to “${c.name}”`;
  const [a, b] = [c.a_label ?? c.a[0]?.wording, c.b_label ?? c.b[0]?.wording];
  const kind = c.a[0]?.kind ?? "";
  if (c.kind === "kind_of") return `“${a}” is a kind of “${b}”`;
  return `${c.kind === "same" ? groupLabel(kind) : `Not the ${groupLabel(kind).toLowerCase()}`}: “${a}” and “${b}”`;
}
