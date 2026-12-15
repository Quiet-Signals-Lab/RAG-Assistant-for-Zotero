// What the map window says and sends about saved maps. Pure: only types are imported.
import type { SavedMap } from "../../../api/graph.ts";
import type { MapSettings } from "./mapState.ts";
import type { ColourTag } from "./colourTags.ts";
import type { Arrange, Point } from "./layouts.ts";

const TITLE_PREFIX = "Map · ";

/** The name offered for a map not saved yet: the header's title without its first word. */
export const defaultName = (title: string): string => (title.startsWith(TITLE_PREFIX) ? title.slice(TITLE_PREFIX.length) : "");

/** A saved map's line in the menu. */
export const optionLine = (m: Pick<SavedMap, "name" | "missing">): string => (m.missing > 0 ? `${m.name} · ${m.missing} no longer indexed` : m.name);

/** `item_ids` already leaves out the papers that have left the index; a map with none left cannot be opened. */
export const openable = (m: Pick<SavedMap, "item_ids">): boolean => m.item_ids.length > 0;

export const missingLine = (n: number): string => `${n} ${n === 1 ? "paper on this map is" : "papers on this map are"} no longer in the index.`;

export const leftOutLine = (n: number): string => `${n} ${n === 1 ? "paper" : "papers"} no longer in the index ${n === 1 ? "was" : "were"} left out.`;

export const goneLine = (name: string): string => `None of the papers on “${name}” are in the index any more, so there is nothing to show.`;

export const NOT_FOUND = "That saved map no longer exists.";

/** What is sent to save a map. Positions are the By connection ones, kept only for papers on the map. */
export function saveBody(name: string, itemIds: string[], seeds: string[], settings: MapSettings, colour_tags: ColourTag[], layout: Arrange, kept: Record<string, Point>): Omit<SavedMap, "id" | "at" | "missing"> {
  const on = new Set(itemIds);
  const positions = Object.fromEntries(Object.entries(kept).filter(([id]) => on.has(id)));
  return { name, item_ids: itemIds, seeds: seeds.filter((id) => on.has(id)), settings, colour_tags, layout, positions };
}

/** The starting papers of a saved map; if none of its seeds is still indexed, every paper counts. */
export function startingPapers(m: Pick<SavedMap, "item_ids" | "seeds">): string[] {
  const on = new Set(m.item_ids);
  const seeds = m.seeds.filter((id) => on.has(id));
  return seeds.length ? seeds : m.item_ids;
}
