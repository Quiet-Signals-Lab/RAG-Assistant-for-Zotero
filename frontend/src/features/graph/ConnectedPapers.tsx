import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { addCorrection, focusItem, getBuildStatus, getItemConnections, undoCorrection, type BuildStatus, type ItemConnections, type Paper, type Reason } from "../../api/graph";
import { statusOf } from "../../api/client";
import { ZoteroLink } from "../../components/ui/ZoteroLink";
import Chain from "../desk/Chain";
import { useDesk } from "../desk/DeskContext";
import { ABOUT } from "./aspects";
import { alsoIn, CLOSED_BY_DEFAULT, connectedIds, contextEntries, contextLine, CORRECTIONS_CHANGED, emptyLine, groupLabel, loadedLine, noCitesLine, notConnected, paperLabel, rowLine, unfinishedLine } from "./logic";
import { openPaperPdf } from "./openPdf";
import PassagePair from "./PassagePair";

const WAIT_MS = 250; // so arrowing through results does not send a request per row
const NO_KEY = "This paper has no Zotero key yet, so this cannot be kept.";
const messageOf = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback);

const Name: React.FC<{ paper: Paper; children: React.ReactNode; className?: string }> = ({ paper, children, className }) =>
  paper.item_key ? (
    <ZoteroLink itemKey={paper.item_key} groupId={paper.group_id} className={className}>{children}</ZoteroLink>
  ) : (
    <span className={className}>{children}</span>
  );

const ConnectedPapers: React.FC<{ itemId: string; onCount?: (count: number | null) => void; onData?: (data: ItemConnections | null) => void; inSearch?: boolean }> = ({ itemId, onCount, onData, inSearch }) => {
  const desk = useDesk();
  // A ref, so a caller passing an inline arrow cannot restart the request on every render.
  const countRef = useRef(onCount);
  countRef.current = onCount;
  const dataRef = useRef(onData);
  dataRef.current = onData;
  const uid = useId();
  const [data, setData] = useState<ItemConnections | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // undefined until the build status has been asked for, so a list is never called complete before it is known to be.
  const [status, setStatus] = useState<BuildStatus | null | undefined>(undefined);
  const [message, setMessage] = useState("");
  const [undoId, setUndoId] = useState<string | null>(null);
  const [openRow, setOpenRow] = useState<string | null>(null);
  const [closed, setClosed] = useState<Set<string>>(() => new Set(CLOSED_BY_DEFAULT));
  const [pending, setPending] = useState(false);
  const [focus, setFocus] = useState<"undo" | "status" | null>(null);
  const cancel = useRef<(() => void) | null>(null);
  const statusRef = useRef<HTMLDivElement>(null);
  const undoRef = useRef<HTMLButtonElement>(null);

  // quiet: a reload after a correction keeps the list on screen.
  const load = useCallback((wait: number, quiet = false): Promise<void> => {
    cancel.current?.();
    const controller = new AbortController();
    const { signal } = controller;
    if (!quiet) {
      setLoading(true);
      setError(null);
      setStatus(undefined);
      setMessage("");
      setUndoId(null);
      countRef.current?.(null);
      dataRef.current?.(null);
    }
    let timer = 0;
    let settle = () => {};
    const done = new Promise<void>((resolve) => {
      settle = resolve;
      timer = window.setTimeout(() => {
        getItemConnections(itemId, signal).then(
          (d) => {
            if (signal.aborted) return;
            setData(d);
            setError(null);
            setLoading(false);
            const ids = connectedIds(d);
            countRef.current?.(ids.length);
            dataRef.current?.(d);
            explain();
            if (!quiet) focusItem(itemId).catch(() => undefined); // so the open paper is labelled next
            settle();
          },
          (e) => {
            if (signal.aborted) return;
            // A 404 means the connections are not built yet, which is not a failure to report.
            const failed = statusOf(e) !== 404;
            setData(null);
            setError(failed ? messageOf(e, "Could not load the connected papers.") : null);
            setLoading(false);
            countRef.current?.(null);
            dataRef.current?.(null);
            explain();
            settle();
          },
        );
      }, wait);
    });
    // Asked on every load: a list with rows can still be missing citations and similar passages.
    function explain() {
      getBuildStatus()
        .catch(() => null)
        .then((s) => !signal.aborted && setStatus(s));
    }
    cancel.current = () => {
      window.clearTimeout(timer);
      controller.abort();
      settle(); // a superseded load must not leave a caller waiting, or "Not connected" stays off for good
    };
    return done;
  }, [itemId]);

  useEffect(() => {
    load(WAIT_MS);
    return () => cancel.current?.();
  }, [load]);

  // A correction added or undone elsewhere (Library, another list) changes what this list hides. Its own are ignored: it reloads itself.
  useEffect(() => {
    const onChange = (e: Event) => {
      if ((e as CustomEvent<string>).detail !== uid) void load(0, true);
    };
    window.addEventListener(CORRECTIONS_CHANGED, onChange);
    return () => window.removeEventListener(CORRECTIONS_CHANGED, onChange);
  }, [load, uid]);

  // Focus moves after the render that removed or restored a row, never onto something that is gone.
  useEffect(() => {
    if (!focus) return;
    (focus === "undo" ? undoRef.current : statusRef.current)?.focus();
    setFocus(null);
  }, [focus, undoId, message]);

  async function remove(paper: Paper, kind: string) {
    const body = data && notConnected(data.item, paper, kind);
    if (!body || pending) return; // the backend does not deduplicate, so a double click would store two
    setPending(true);
    try {
      const row = await addCorrection(body);
      window.dispatchEvent(new CustomEvent(CORRECTIONS_CHANGED, { detail: uid }));
      await load(0, true);
      setMessage(`${paperLabel(paper)} is no longer listed under ${groupLabel(kind)}.`);
      setUndoId(row.id);
      setFocus("undo");
    } catch (e) {
      setUndoId(null);
      setMessage(`Could not keep that correction: ${messageOf(e, "the request failed.")}`);
      setFocus("status");
    } finally {
      setPending(false);
    }
  }

  async function undo() {
    if (!undoId) return;
    try {
      await undoCorrection(undoId);
      window.dispatchEvent(new CustomEvent(CORRECTIONS_CHANGED, { detail: uid }));
      await load(0, true);
      setMessage("Put back.");
      setUndoId(null);
    } catch (e) {
      setMessage(`Could not put it back: ${messageOf(e, "the request failed.")}`);
    }
    setFocus("status");
  }

  async function openBoth(item: Paper, paper: Paper, reasons: Reason[]) {
    const problems: string[] = [];
    for (const [p, page] of [[item, reasons[0]?.a?.page], [paper, reasons[0]?.b?.page]] as const) {
      try {
        await openPaperPdf(p.item_id, page);
      } catch (e) {
        problems.push(`Could not open ${paperLabel(p)}: ${messageOf(e, "the PDF did not open.")}`);
      }
    }
    if (!problems.length) return;
    setUndoId(null);
    setMessage(problems.join(" "));
  }

  function withAll(choice: string) {
    if (!data) return;
    const ids = connectedIds(data);
    const n = ids.length;
    setUndoId(null);
    if (choice === "context") {
      const fresh = contextEntries(data).filter((e) => !desk.inContext(e.itemId));
      if (fresh.length) desk.addPapersToContext(fresh, "Connected to " + paperLabel(data.item));
      setMessage(contextLine(fresh.length, n));
    } else if (choice === "search") {
      desk.searchWithin({ itemIds: ids, label: `${n} ${n === 1 ? "paper" : "papers"} connected to ${paperLabel(data.item)}` });
      setMessage(`Searching within ${n} connected ${n === 1 ? "paper" : "papers"}. Type what to look for.`);
    }
  }

  function toggleContext(data: ItemConnections, paper: Paper) {
    setUndoId(null);
    if (desk.inContext(paper.item_id)) {
      desk.removeFromContext(paper.item_id);
      setMessage(`${paperLabel(paper)} removed from the RAG Chat context.`);
    } else {
      desk.addPapersToContext(contextEntries(data, paper.item_id), "Connected to " + paperLabel(data.item));
      setMessage(`${paperLabel(paper)} added to the RAG Chat context.`);
    }
  }

  const total = data ? connectedIds(data).length : 0;
  // One live region says what loading found as well as what the reader did, so a finished load is spoken too.
  const empty = status === undefined ? "" : emptyLine(status, !!error);
  const note = !loading && total > 0 && status !== undefined ? unfinishedLine(status) : "";
  const emptyShown = !loading && !message && total === 0 && !!empty;
  const said = loading ? "Looking for connected papers…" : message || (total ? loadedLine(total) : empty);
  const groups = loading ? [] : [...(data?.groups.some((g) => g.kind === "cites") ? [] : [{ kind: "cites", rows: [] }]), ...(data?.groups ?? [])]
    .sort((x, y) => Number(y.kind === "cites") - Number(x.kind === "cites"));

  return (
    <section className="connected" aria-label="Connected papers">
      <div className={emptyShown ? "connected__status connected__empty" : "connected__status"} role="status" aria-live="polite" tabIndex={-1} ref={statusRef}>
        {said}
        {note && <> {note}</>}
        {!loading && undoId && (
          <>
            {" "}
            <button type="button" className="link-button" ref={undoRef} onClick={undo}>Undo</button>
          </>
        )}
      </div>

      {error && (
        <div className="desk-notice desk-notice--error" role="alert">
          <p>{error}</p>
          <button type="button" className="btn" onClick={() => load(0)}>Try again</button>
        </div>
      )}

      {total > 0 && (inSearch ? (
        <details className="connected__all">
          <summary>With all {total} connected {total === 1 ? "paper" : "papers"}</summary>
          <div className="connected__actions">
            <button type="button" className="btn" onClick={() => withAll("context")}>Add connected papers to context</button>
            <button type="button" className="btn" onClick={() => withAll("search")}>Search within connected papers</button>
          </div>
        </details>
      ) : (
        <button type="button" className="btn" onClick={() => withAll("context")}>Add connected papers to context</button>
      ))}

      {groups.map((g) => (
        <details
          key={g.kind}
          className="connected__group"
          open={!closed.has(g.kind)}
          onToggle={(e) => {
            const open = e.currentTarget.open;
            setClosed((prev) => {
              const next = new Set(prev);
              if (open) next.delete(g.kind);
              else next.add(g.kind);
              return next;
            });
          }}
        >
          <summary><h3 className="desk-label">{groupLabel(g.kind)}{data ? ` · ${g.rows.length}` : ""}</h3></summary>
          {g.kind === "cites" && data && g.rows.length === 0 && !!noCitesLine(status) && <p className="connected__none">{noCitesLine(status)}</p>}
          {data && <ul className="connected__rows">
            {g.rows.map(({ paper, reasons }) => {
              const key = `${g.kind}:${paper.item_id}`;
              const open = openRow === key;
              const detailId = `${uid}-${key}`;
              const body = notConnected(data.item, paper, g.kind);
              return (
                <li key={key} className={open ? "connected__row connected__row--open" : "connected__row"}>
                  <Name paper={paper} className="connected__name">{paperLabel(paper)}. {paper.title}</Name>
                  <button
                    type="button"
                    className="connected__toggle"
                    aria-expanded={open}
                    aria-controls={detailId}
                    onClick={() => setOpenRow(open ? null : key)}
                  >
                    {rowLine(g.kind, reasons, alsoIn(data, paper.item_id, g.kind))}
                    <span className="sr-only">, {open ? "hide" : "show"} the passages for {paperLabel(paper)}</span>
                  </button>
                  {open && (
                    <div id={detailId} className="connected__detail">
                      {reasons.map((r, i) => (
                        <React.Fragment key={i}>
                          {r.kind === "cites" && <p className="connected__entry"><span className="desk-label">Reference entry</span>{r.detail}</p>}
                          {r.kind === "similar" && r.aspect && <p className="connected__about">About {ABOUT[r.aspect] ?? r.aspect}</p>}
                          <PassagePair
                            a={r.a}
                            b={r.b}
                            aLabel={<Name paper={data.item}>This paper</Name>}
                            bLabel={<Name paper={paper}>{paperLabel(paper)}</Name>}
                          />
                        </React.Fragment>
                      ))}
                      <div className="connected__actions">
                        <button type="button" className="btn btn--primary" onClick={() => openBoth(data.item, paper, reasons)}>Open both</button>
                        <button
                          type="button"
                          className="btn btn--context"
                          aria-pressed={desk.inContext(paper.item_id)}
                          onClick={() => toggleContext(data, paper)}
                        >
                          {desk.inContext(paper.item_id) ? "Added to context" : "Add to context"}
                        </button>
                        <button
                          type="button"
                          className="link-button"
                          aria-disabled={!body || pending}
                          aria-describedby={body ? undefined : `${detailId}-note`}
                          onClick={() => remove(paper, g.kind)}
                        >
                          Not connected
                        </button>
                        {!body && <span id={`${detailId}-note`} className="connected__note">{NO_KEY}</span>}
                      </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>}
          {g.kind === "cites" && <Chain itemId={itemId} />}
        </details>
      ))}
    </section>
  );
};

export default ConnectedPapers;
