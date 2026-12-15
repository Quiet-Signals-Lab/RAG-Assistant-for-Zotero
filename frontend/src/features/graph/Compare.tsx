import React, { useEffect, useState } from "react";
import { statusOf } from "../../api/client";
import { getCompare, type CompareTable } from "../../api/graph";
import { ZoteroLink } from "../../components/ui/ZoteroLink";
import { useSettings } from "../../contexts/SettingsContext";
import { fileStem, Highlighted, saveFile } from "../desk/parts";
import { COLUMNS } from "./aspects.ts";
import { compareCsv, compareMarkdown } from "./compareExport.ts";
import { paperLabel } from "./logic.ts";
import Menu from "./Menu";
import { compareColumns, shownColumns, toggledColumns } from "./things";

const POLL_MS = 2000;

const Compare: React.FC<{ itemIds: string[]; title: string; onClose: () => void }> = ({ itemIds, title, onClose }) => {
  const { settings } = useSettings();
  const cloud = settings.graphCloud === true;
  const [picked, setPicked] = useState<string[]>(COLUMNS.map((c) => c.id));
  const [table, setTable] = useState<CompareTable | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const offered = compareColumns(settings.graphLookFor);
  const shown = shownColumns(picked, settings.graphLookFor);
  const ids = itemIds.join(",");
  const columnKey = shown.map((c) => c.id).join(",");

  // Rows of another set of papers must not stay under the new title, or be exported with it.
  useEffect(() => setTable(null), [ids]);

  useEffect(() => {
    let controller = new AbortController();
    let timer: number | undefined;
    const load = () => {
      controller = new AbortController();
      getCompare({ item_ids: ids ? ids.split(",") : [], columns: columnKey.split(","), cloud }, controller.signal)
        .then((t) => {
          setTable(t);
          setFailure(null);
          if (t.working) timer = window.setTimeout(load, POLL_MS);
        })
        .catch((e: unknown) => {
          if ((e as { name?: string })?.name === "AbortError") return;
          setFailure(e instanceof Error ? e.message : "The table could not be built.");
          if (statusOf(e) === 409) timer = window.setTimeout(load, POLL_MS); // indexing: carry on by itself once it ends
        });
    };
    load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [ids, columnKey, cloud]);

  const toggle = (id: string) => setPicked((p) => toggledColumns(p, id, settings.graphLookFor));

  function save(kind: "md" | "csv") {
    if (!table) return;
    const date = new Date().toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });
    const body = { title, date, columns: shown, rows: table.rows };
    if (kind === "md") saveFile(`compare-${fileStem(title)}.md`, compareMarkdown(body), "text/markdown");
    else saveFile(`compare-${fileStem(title)}.csv`, compareCsv(body), "text/csv");
  }

  const error = failure ?? table?.error ?? null;
  return (
    <section className="compare" aria-label="Compare">
      <div className="panel-head panel-head--page">
        <h2 className="panel-head__title">Compare · {title}</h2>
      </div>
      <div className="toolbar">
        <Menu label="Columns">
          {() => offered.map((c) => (
            <label key={c.id}>
              <input type="checkbox" checked={shown.some((s) => s.id === c.id)} disabled={shown.length === 1 && shown[0].id === c.id} onChange={() => toggle(c.id)} />
              {c.label}
            </label>
          ))}
        </Menu>
        <Menu label="Export">
          {(close) => (
            <>
              <button type="button" className="btn" disabled={!table} onClick={() => { save("md"); close(); }}>Markdown (.md)</button>
              <button type="button" className="btn" disabled={!table} onClick={() => { save("csv"); close(); }}>CSV (.csv)</button>
            </>
          )}
        </Menu>
        <button type="button" className="link-button" onClick={onClose}>Close</button>
      </div>
      <div role="status" aria-live="polite">
        {table?.working && <p>Finding passages for {table.pending} cells…</p>}
        {table && table.total > table.rows.length && <p>Showing the first {table.rows.length} of {table.total} papers.</p>}
        {error && <p className="desk-notice desk-notice--error">{error}</p>}
      </div>
      <div className="compare__scroll" role="region" aria-label="Comparison table" tabIndex={0}>
        <table>
          <thead>
            <tr>
              <th scope="col">Paper</th>
              {shown.map((c) => <th key={c.id} scope="col">{c.label}</th>)}
            </tr>
          </thead>
          <tbody>
            {(table?.rows ?? []).map((row) => (
              <tr key={row.paper.item_id}>
                <th scope="row" className="compare__paper">
                  <ZoteroLink itemKey={row.paper.item_key} groupId={row.paper.group_id}>{paperLabel(row.paper)}</ZoteroLink>
                </th>
                {shown.map((c) => {
                  const cell = row.cells[c.id];
                  return (
                    <td key={c.id}>
                      {cell === undefined || (cell === null && table?.working) ? "Looking…"
                        : cell === null ? "Not worked out yet"
                        : cell.passage ? (
                          <>
                            <blockquote className="compare__quote"><Highlighted text={cell.passage.text} spans={cell.passage.mark ? [cell.passage.mark] : undefined} /></blockquote>
                            {cell.passage.page !== null && <span className="compare__page">p. {cell.passage.page}</span>}
                          </>
                        ) : "No passage found"}
                      {cell?.things?.map((t) => <span key={t.id} className="chip">{t.name}</span>)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
};

export default Compare;
