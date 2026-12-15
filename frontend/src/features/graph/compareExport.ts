// Compare's table as Markdown and CSV. Pure: the node check runs it.
import type { CompareRow } from "../../api/graph";
import { paperLabel } from "./logic.ts";

export interface CompareExport { title: string; date: string; columns: { id: string; label: string }[]; rows: CompareRow[] }

const NONE = "No passage found";
const NOT_YET = "Not worked out yet";

const paperCell = (p: CompareRow["paper"]) => (p.authors.length ? `${paperLabel(p)}. ${p.title}` : paperLabel(p));
const squash = (text: string) => text.replace(/\s+/g, " ").trim();
type Cell = NonNullable<CompareRow["cells"][string]>;
/** A thing cell adds the names of its things after the passage. */
const withThings = (text: string, c: Cell, esc = (t: string) => t) => (c.things?.length ? `${text} — ${esc(c.things.map((t) => t.name).join("; "))}` : text);
const mdText = (text: string) => squash(text).replace(/\|/g, "\\|");

export function compareMarkdown(t: CompareExport): string {
  const cell = (c: CompareRow["cells"][string] | undefined) => {
    if (!c) return NOT_YET;
    if (!c.passage) return withThings(NONE, c, mdText);
    const page = c.passage.page === null ? "" : ` (p. ${c.passage.page})`;
    return withThings(`“${mdText(c.passage.text)}”${page}`, c, mdText);
  };
  return [
    `# Compare: ${t.title}`, "", `From my Zotero library, ${t.date}.`, "",
    `| Paper | ${t.columns.map((c) => c.label).join(" | ")} |`,
    `| --- | ${t.columns.map(() => "---").join(" | ")} |`,
    ...t.rows.map((r) => `| ${[mdText(paperCell(r.paper)), ...t.columns.map((c) => cell(r.cells[c.id]))].join(" | ")} |`),
    "",
  ].join("\n");
}

const field = (value: string) => {
  const safe = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value; // a spreadsheet would run it as a formula
  return /[",\r\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
};

export function compareCsv(t: CompareExport): string {
  const lines = [
    ["Paper", "Year", "Zotero key", ...t.columns.flatMap((c) => [c.label, `${c.label} page`])],
    ...t.rows.map((r) => [
      paperCell(r.paper), r.paper.year === null ? "" : String(r.paper.year), r.paper.item_key,
      ...t.columns.flatMap((c) => {
        const cell = r.cells[c.id];
        if (!cell) return [NOT_YET, ""];
        if (!cell.passage) return [withThings(NONE, cell), ""];
        return [withThings(squash(cell.passage.text), cell), cell.passage.page === null ? "" : String(cell.passage.page)];
      }),
    ]),
  ];
  return "\uFEFF" + lines.map((l) => l.map(field).join(",") + "\r\n").join("");
}
