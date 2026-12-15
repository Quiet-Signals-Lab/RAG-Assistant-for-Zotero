// Where papers sit when the map is arranged by year or by author. Pure, no imports: the node check runs it.
export type Arrange = "connection" | "year" | "author";
export interface LayoutPaper { item_id: string; year: number | null; authors: string[] }
export interface Point { x: number; y: number }
export interface Group { label: string; item_ids: string[] }
export interface Arrangement {
  positions: Record<string, Point>;
  columns: { label: string; x: number }[];
  rows: { label: string; y: number }[];
  groups: Group[];
}

export const COLUMN = 180;
export const ROW = 64;
export const BAND_GAP = 32;
const NO_YEAR = "No year";
const OTHER = "Other authors";

// One column per year that has a paper, oldest first, then papers with no year.
function columnsOf(papers: LayoutPaper[]): { label: string; x: number }[] {
  const years = [...new Set(papers.flatMap((p) => (p.year === null ? [] : [p.year])))].sort((a, b) => a - b);
  const labels = years.map(String);
  if (papers.some((p) => p.year === null)) labels.push(NO_YEAR);
  return labels.map((label, i) => ({ label, x: i * COLUMN }));
}

const columnLabel = (p: LayoutPaper) => (p.year === null ? NO_YEAR : String(p.year));

export function byYear(papers: LayoutPaper[]): Arrangement {
  const columns = columnsOf(papers);
  const groups: Group[] = columns.map((c) => ({ label: c.label, item_ids: [] }));
  const positions: Record<string, Point> = {};
  columns.forEach((c, i) => {
    for (const p of papers) {
      if (columnLabel(p) !== c.label) continue;
      positions[p.item_id] = { x: c.x, y: groups[i].item_ids.length * ROW };
      groups[i].item_ids.push(p.item_id);
    }
  });
  return { positions, columns, rows: [], groups };
}

// Oldest first, no year last. Array.sort is stable.
const byAge = (a: LayoutPaper, b: LayoutPaper) => (a.year ?? Infinity) - (b.year ?? Infinity);

export function authorRows(papers: LayoutPaper[]): Group[] {
  const rows: Group[] = [];
  let left = papers;
  for (;;) {
    const counts = new Map<string, number>();
    for (const p of left) for (const a of new Set(p.authors)) counts.set(a, (counts.get(a) ?? 0) + 1);
    let best = "";
    let most = 0;
    for (const [name, n] of counts) {
      if (n > most || (n === most && name.localeCompare(best) < 0)) [best, most] = [name, n];
    }
    if (most < 2) break;
    rows.push({ label: best, item_ids: left.filter((p) => p.authors.includes(best)).sort(byAge).map((p) => p.item_id) });
    left = left.filter((p) => !p.authors.includes(best));
  }
  if (left.length) rows.push({ label: OTHER, item_ids: [...left].sort(byAge).map((p) => p.item_id) });
  return rows;
}

export function byAuthor(papers: LayoutPaper[]): Arrangement {
  const columns = columnsOf(papers);
  const x = new Map(columns.map((c) => [c.label, c.x]));
  const byId = new Map(papers.map((p) => [p.item_id, p]));
  const groups = authorRows(papers);
  const positions: Record<string, Point> = {};
  const rows: { label: string; y: number }[] = [];
  let y = 0;
  for (const g of groups) {
    rows.push({ label: g.label, y });
    const depth = new Map<number, number>();
    let deepest = 0;
    for (const id of g.item_ids) {
      const px = x.get(columnLabel(byId.get(id)!))!;
      const n = depth.get(px) ?? 0;
      depth.set(px, n + 1);
      positions[id] = { x: px, y: y + n * ROW };
      deepest = Math.max(deepest, n + 1);
    }
    y += deepest * ROW + BAND_GAP;
  }
  return { positions, columns, rows, groups };
}
