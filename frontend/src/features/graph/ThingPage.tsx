import React, { useEffect, useId, useRef, useState } from "react";
import { addCorrection, getThing, undoCorrection, type CorrectionBody, type MentionRef, type ThingPage as Page } from "../../api/graph";
import { ZoteroLink } from "../../components/ui/ZoteroLink";
import { useDesk } from "../desk/DeskContext";
import { Highlighted } from "../desk/parts";
import { CORRECTIONS_CHANGED, paperLabel } from "./logic.ts";
import Menu from "./Menu";
import { openGraph } from "./open";
import { kindLabel, mergeBody, nextId, notThisBody, notThisLabel, renameBody, roleLabel, splitOffBody, wordingCount } from "./things.ts";

const messageOf = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback);

/** The papers that mention one shared thing, and the ways to correct it. */
const ThingPage: React.FC<{ thingId: string; onOpen: (id: string) => void; onClose: () => void }> = ({ thingId, onOpen, onClose }) => {
  const desk = useDesk();
  const uid = useId();
  const headId = `${uid}-head`;
  const [id, setId] = useState(thingId);
  const [version, setVersion] = useState(0); // bumps a reload when a correction leaves the id as it was
  const [page, setPage] = useState<Page | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [gone, setGone] = useState(false);
  const [message, setMessage] = useState("");
  const [undo, setUndo] = useState<{ correction: string; back: string } | null>(null);
  const [mode, setMode] = useState<"rename" | "merge" | null>(null);
  const [name, setName] = useState("");
  const [other, setOther] = useState("");
  const [pending, setPending] = useState(false);
  const [focus, setFocus] = useState<"undo" | "head" | null>(null);
  const headRef = useRef<HTMLHeadingElement>(null);
  const undoRef = useRef<HTMLButtonElement>(null);

  // Another thing opened from this page (broader, narrower) starts clean.
  useEffect(() => {
    setId(thingId);
    setMessage("");
    setUndo(null);
    setMode(null);
  }, [thingId]);

  useEffect(() => {
    const controller = new AbortController();
    getThing(id, controller.signal).then(
      (p) => {
        setPage(p);
        setError(null);
        setGone(false);
        setPending(false); // actions stay off until the page shows what the correction did
      },
      (e) => {
        if ((e as { name?: string })?.name === "AbortError") return;
        setPage(null);
        setError(messageOf(e, "Could not load this page."));
        setPending(false);
      },
    );
    return () => controller.abort();
  }, [id, version]);

  // Focus moves after the render that shows the button or heading, never onto something not there yet.
  useEffect(() => {
    if (!focus) return;
    (focus === "undo" ? undoRef.current : headRef.current)?.focus();
    setFocus(null);
  }, [focus, undo, page, gone]);

  async function act(body: CorrectionBody | null, removed: MentionRef[], said: string) {
    if (!page || !body || pending) return; // never a null body; the backend does not deduplicate either
    setPending(true);
    try {
      const row = await addCorrection(body);
      window.dispatchEvent(new CustomEvent(CORRECTIONS_CHANGED, { detail: uid }));
      const next = nextId(page, removed);
      setMode(null);
      setMessage(said);
      setUndo({ correction: row.id, back: page.id });
      if (next === null) {
        setGone(true);
        setPending(false);
      } else if (next === id) setVersion((v) => v + 1);
      else setId(next);
      setFocus("undo");
    } catch (e) {
      setMessage(`Could not keep that correction: ${messageOf(e, "the request failed.")}`);
      setPending(false);
    }
  }

  async function undoLast() {
    if (!undo || pending) return;
    setPending(true);
    try {
      await undoCorrection(undo.correction);
      window.dispatchEvent(new CustomEvent(CORRECTIONS_CHANGED, { detail: uid }));
      setMessage("Put back.");
      setGone(false);
      setUndo(null);
      if (undo.back === id) setVersion((v) => v + 1);
      else setId(undo.back);
      setFocus("head");
    } catch (e) {
      setMessage(`Could not put it back: ${messageOf(e, "the request failed.")}`);
      setPending(false);
    }
  }

  const status = (
    <div role="status" aria-live="polite">
      {message}
      {undo && <> <button type="button" className="link-button" ref={undoRef} aria-disabled={pending} onClick={undoLast}>Undo</button></>}
    </div>
  );

  const kind = page?.kind ?? "thing";
  // One live region for every branch, so it is never remounted and what a correction did is announced.
  const wrap = (body: React.ReactNode, labelled = false) => (
    <section className="thing-page" aria-labelledby={labelled ? headId : undefined} aria-label={labelled ? undefined : "Shared thing"}>
      {body}
      {status}
    </section>
  );
  if (error || gone || !page) {
    return wrap(
      <>
        {error ? <p className="desk-notice desk-notice--error">{error}</p>
          : gone ? <p>This {kind} is no longer shared by two of your papers.</p>
          : <p>Loading…</p>}
        <button type="button" className="link-button" onClick={onClose}>Back to connected papers</button>
      </>,
    );
  }

  const picked = page.others.find((o) => o.id === other) ?? page.others[0];
  const rename = renameBody(page, name);
  const merge = picked ? mergeBody(page, picked) : null;
  const ids = page.papers.map((p) => p.paper.item_id);
  return wrap(
    <>
      <button type="button" className="link-button" onClick={onClose}>Back to connected papers</button>
      <h3 id={headId} tabIndex={-1} ref={headRef}><span className="chip__kind">{kindLabel(kind)}</span> {page.name}</h3>
      <div className="thing-page__change">
        <Menu label="Change…" ariaLabel={`Change this ${kind}`}>
          {(close) => (
            <>
              <button type="button" className="btn" onClick={() => { setName(page.name); setMode("rename"); close(); }}>Rename…</button>
              {page.others.length > 0 && <button type="button" className="btn" onClick={() => { setOther(page.others[0].id); setMode("merge"); close(); }}>Merge with…</button>}
            </>
          )}
        </Menu>
        {mode === "rename" && (
          <>
            <input type="text" aria-label={`New name for this ${kind}`} value={name}
              autoFocus
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && rename && !pending) act(rename, [], "Renamed.");
                else if (e.key === "Escape") {
                  e.stopPropagation(); // not the page's own Escape, which would close it
                  setMode(null);
                }
              }}
            />
            <button type="button" className="btn btn--primary" disabled={!rename || pending} onClick={() => act(rename, [], "Renamed.")}>Save</button>
            <button type="button" className="link-button" onClick={() => setMode(null)}>Cancel</button>
          </>
        )}
        {mode === "merge" && picked && (
          <>
            <select aria-label={`Merge this ${kind} with`} value={picked.id} autoFocus onChange={(e) => setOther(e.target.value)}>
              {page.others.map((o) => <option key={o.id} value={o.id}>{o.name} · {o.papers} papers</option>)}
            </select>
            <button type="button" className="btn btn--primary" disabled={!merge || pending} onClick={() => act(merge, [], "Merged.")}>Merge</button>
            <button type="button" className="link-button" onClick={() => setMode(null)}>Cancel</button>
          </>
        )}
      </div>

      <div className="thing-page__also">
        {wordingCount(page) > 1 && (
          <>
            <span className="chip__kind">Also written as</span>
            <ul className="thing-page__wordings">
              {page.wordings.map((w) => {
                const body = splitOffBody(page, w.wording);
                return (
                  <li key={w.wording}>
                    <span className="chip">{w.surface} · {w.papers}</span>
                    {body && <button type="button" className="link-button" aria-label={`Split off ${w.surface}`} disabled={pending} onClick={() => act(body, w.refs, "Split off.")}>Split off</button>}
                  </li>
                );
              })}
            </ul>
          </>
        )}
        {([["Broader", page.broader], ["Narrower", page.narrower]] as const).map(([label, list]) => list.length > 0 && (
          <p key={label}>
            <span className="chip__kind">{label}</span>{" "}
            {list.map((t) => <button key={t.id} type="button" className="link-button" onClick={() => onOpen(t.id)}>{t.name}</button>)}
          </p>
        ))}
      </div>

      <div className="thing-page__bar">
        <span>{ids.length} papers</span>
        <button type="button" className="btn btn--primary" onClick={() => openGraph(ids)}>Map these</button>
        <button type="button" className="btn" onClick={() => { desk.setCompare({ itemIds: ids, title: `${ids.length} papers: ${page.name}` }); desk.setPane("browse"); }}>Compare these</button>
      </div>

      <ol className="thing-page__papers">
        {page.papers.map((row) => (
          <li key={`${row.paper.item_id}:${row.mention.wording}`}>
            <span className="connected__name">
              <ZoteroLink itemKey={row.paper.item_key} groupId={row.paper.group_id}>{paperLabel(row.paper)}. {row.paper.title}</ZoteroLink>
            </span>
            <p className="connected__note">{roleLabel(row.role)}{row.passage?.page ? ` · p. ${row.passage.page}` : ""}</p>
            {row.passage && (
              <blockquote className="passage__text"><Highlighted text={row.passage.text} spans={row.passage.mark ? [row.passage.mark] : undefined} /></blockquote>
            )}
            <button type="button" className="link-button" aria-label={`${notThisLabel(kind)} in ${paperLabel(row.paper)}`} disabled={pending} onClick={() => act(notThisBody(page, row), [row.mention], `Removed from this ${kind}.`)}>
              {notThisLabel(kind)}
            </button>
          </li>
        ))}
      </ol>
    </>,
    true,
  );
};

export default ThingPage;
