// What the map window may ask of the main window. The main window writes desk.json from these, so anything
// that is not one of the three shapes below is dropped here. Pure: only a type is imported.
import type { ContextSeed } from "./logic.ts";

export type GraphAction =
  | { type: "open"; itemIds: string[] }
  | { type: "show"; itemId: string; label: string; title: string }
  | { type: "context"; entries: ContextSeed[]; from: string };

const MAX_IDS = 200, MAX_ENTRIES = 60, LABEL = 300, TITLE = 500, TEXT = 4000;

const isId = (v: unknown): v is string => typeof v === "string" && /^\d{1,12}$/.test(v);
const text = (v: unknown, max: number): string => (typeof v === "string" ? v.slice(0, max) : "");
const record = (v: unknown): Record<string, unknown> | null => (typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : null);

export function parseGraphAction(raw: unknown): GraphAction | null {
  const a = record(raw);
  if (!a) return null;
  if (a.type === "open") return { type: "open", itemIds: (Array.isArray(a.itemIds) ? a.itemIds : []).filter(isId).slice(0, MAX_IDS) };
  if (a.type === "show") {
    return isId(a.itemId) ? { type: "show", itemId: a.itemId, label: text(a.label, LABEL), title: text(a.title, TITLE) } : null;
  }
  if (a.type === "context") {
    const entries: ContextSeed[] = [];
    for (const item of Array.isArray(a.entries) ? a.entries : []) {
      const e = record(item);
      if (!e || !isId(e.itemId)) continue;
      const page = typeof e.page === "number" && Number.isFinite(e.page) ? e.page : null;
      entries.push({ itemId: e.itemId, label: text(e.label, LABEL), page, text: text(e.text, TEXT) });
      if (entries.length === MAX_ENTRIES) break;
    }
    return entries.length ? { type: "context", entries, from: text(a.from, LABEL) } : null;
  }
  return null;
}
