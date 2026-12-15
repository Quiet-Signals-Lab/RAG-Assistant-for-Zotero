import React, { useEffect, useRef, useState } from "react";
import { addCorrection, getLink, type GraphMap, type LinkDetail } from "../../../api/graph";
import { ZoteroLink } from "../../../components/ui/ZoteroLink";
import { getElectronAPI } from "../../../utils/electron";
import { notConnected, paperLabel } from "../logic";
import PassagePair from "../PassagePair";
import { coloursFor, type ColourTag } from "./colourTags";
import { linkLine, nodeLabel, reasonLine } from "./edgeText";
import type { Group } from "./layouts";
import type { Selection } from "./mapState";

type MapPaper = GraphMap["papers"][number];

interface Props {
  map: GraphMap;
  hidden: string[];
  groups: Group[] | null;
  tags: ColourTag[];
  selection: Selection;
  onSelect(selection: Selection): void;
  onExpand(itemId: string): void;
  onChanged(): void;
}

const NO_KEY = "This paper has no Zotero key yet, so this cannot be kept.";

/** The colour tags a paper carries, by name: the dots alone say nothing to a screen reader. */
const tagsOf = (paper: MapPaper, tags: ColourTag[]) => tags.filter((t) => paper.attributes.some((a) => a.kind === t.kind && a.name === t.name));

const Why: React.FC<{ a: string; b: string; onChanged(): void }> = ({ a, b, onChanged }) => {
  const [detail, setDetail] = useState<LinkDetail | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setDetail(null);
    setError("");
    getLink(a, b, controller.signal).then(
      (d) => !controller.signal.aborted && setDetail(d),
      (e) => !controller.signal.aborted && setError(e instanceof Error ? e.message : "Could not load why these papers are linked."),
    );
    return () => controller.abort();
  }, [a, b]);

  async function remove(body: NonNullable<ReturnType<typeof notConnected>>) {
    if (pending) return; // the backend does not deduplicate, so a double click would store two
    setPending(true);
    try {
      await addCorrection(body);
      onChanged();
    } catch (e) {
      setError(`Could not keep that correction: ${e instanceof Error ? e.message : "the request failed."}`);
    } finally {
      setPending(false);
    }
  }

  if (error) return <p className="desk-notice desk-notice--error" role="alert">{error}</p>;
  if (!detail) return <p className="graph-list__hint">Loading…</p>;
  const [la, lb] = [paperLabel(detail.a), paperLabel(detail.b)];
  const name = (p: LinkDetail["a"], label: string) => <ZoteroLink itemKey={p.item_key} groupId={p.group_id}>{label}</ZoteroLink>;
  return (
    <div className="graph-why">
      <h3 className="desk-label"><span className="graph-list__serif">{name(detail.a, la)} ↔ {name(detail.b, lb)}</span></h3>
      {detail.reasons.map((r, i) => {
        const body = notConnected(detail.a, detail.b, r.kind, r);
        return (
          <div key={i} className="graph-why__reason">
            <p>{reasonLine(r, la, lb)}</p>
            {(r.a || r.b) && <PassagePair a={r.a} b={r.b} aLabel={name(detail.a, la)} bLabel={name(detail.b, lb)} />}
            <button type="button" className="link-button" disabled={!body || pending} onClick={() => body && remove(body)}>Not connected</button>
            {!body && <span className="graph-list__hint"> {NO_KEY}</span>}
          </div>
        );
      })}
    </div>
  );
};

const Actions: React.FC<{ paper: MapPaper; onExpand(itemId: string): void }> = ({ paper, onExpand }) => {
  const menu = useRef<HTMLDetailsElement>(null);
  const [said, setSaid] = useState("");
  const api = getElectronAPI();

  function choose(run: () => void, message: string) {
    run();
    setSaid(message);
    if (menu.current) menu.current.open = false;
    menu.current?.querySelector("summary")?.focus(); // the button that was pressed is gone with the menu
  }
  const label = paperLabel(paper);
  return (
    <>
      <details className="graph-menu" ref={menu}>
        <summary>Actions…</summary>
        <div className="graph-menu__items">
          <button type="button" className="btn" onClick={() => choose(() => onExpand(paper.item_id), "")}>Bring in its connections</button>
          {api && (
            <>
              <button type="button" className="btn" onClick={() => choose(() => api.sendGraphAction({ type: "show", itemId: paper.item_id, label, title: paper.title }), "Shown in Search.")}>Show in Search</button>
              <button
                type="button"
                className="btn"
                onClick={() => choose(() => api.sendGraphAction({ type: "context", from: document.title, entries: [{ itemId: paper.item_id, label, page: null, text: "" }] }), "Added to the RAG Chat context.")}
              >
                Add to context
              </button>
            </>
          )}
        </div>
      </details>
      <span className="graph-list__hint" role="status" aria-live="polite">{said}</span>
    </>
  );
};

const MapList: React.FC<Props> = ({ map, hidden, groups, tags, selection, onSelect, onExpand, onChanged }) => {
  const why = useRef<HTMLElement>(null);
  const [focusWhy, setFocusWhy] = useState(false);
  // Choosing a line unmounts the paper's row and the button pressed in it, so focus goes to the reason that replaces it.
  useEffect(() => {
    if (focusWhy && selection && "link" in selection) {
      why.current?.focus();
      setFocusWhy(false);
    }
  }, [focusWhy, selection]);
  const gone = new Set(hidden);
  const visible = map.papers.filter((p) => !gone.has(p.item_id));
  const byId = new Map(map.papers.map((p) => [p.item_id, p]));
  const selectedId = selection && "paper" in selection ? selection.paper : null;

  const row = (paper: MapPaper) => {
    const selected = paper.item_id === selectedId;
    const marked = tagsOf(paper, tags);
    const linked = selected
      ? map.links.filter((l) => (l.a === paper.item_id || l.b === paper.item_id) && !gone.has(l.a) && !gone.has(l.b))
      : [];
    return (
      <li key={paper.item_id} data-item={paper.item_id} className={selected ? "graph-list__row graph-list__row--selected" : "graph-list__row"}>
        <span className="graph-list__head">
          {marked.length > 0 && (
            <>
              <span className="graph-list__dots" aria-hidden="true">
                {coloursFor(tags, paper.attributes).map((c) => <span key={c} className="colour-tag" style={{ background: `var(--tag-${c + 1})` }} />)}
              </span>
              <span className="sr-only">Colour tags: {marked.map((t) => t.name).join(", ")}</span>
            </>
          )}
          <span className="graph-list__name graph-list__serif">
            <ZoteroLink itemKey={paper.item_key} groupId={paper.group_id}>{paperLabel(paper)}</ZoteroLink>
          </span>
        </span>
        <button
          type="button"
          className="graph-list__pick"
          aria-pressed={selected}
          aria-label={`${paper.title}, ${paperLabel(paper)}`}
          onClick={() => onSelect(selected ? null : { paper: paper.item_id })}
        >
          {paper.title}
        </button>
        {selected && (
          <>
            <Actions paper={paper} onExpand={onExpand} />
            {linked.length > 0 && (
              <div className="graph-list__linked">
                <h4 className="desk-label">Linked to</h4>
                {linked.map((l) => {
                  const otherId = l.a === paper.item_id ? l.b : l.a;
                  const other = byId.get(otherId);
                  return other && (
                    <button key={`${l.a}:${l.b}`} type="button" className="graph-list__link" onClick={() => { setFocusWhy(true); onSelect({ link: [l.a, l.b] }); }}>
                      {nodeLabel(other)} {linkLine(l.reasons, l.a === paper.item_id)}
                    </button>
                  );
                })}
              </div>
            )}
          </>
        )}
      </li>
    );
  };

  const shown = new Set(visible.map((p) => p.item_id));
  return (
    <div className="graph-panel">
      <section aria-label="Why linked" tabIndex={-1} ref={why} aria-live="polite">
        {selection && "link" in selection ? (
          <Why a={selection.link[0]} b={selection.link[1]} onChanged={onChanged} />
        ) : (
          <p className="graph-list__hint">Select a line to see why two papers are linked.</p>
        )}
      </section>
      <section aria-labelledby="graph-list-heading">
        <h2 id="graph-list-heading" className="desk-label">Papers on this map · {visible.length}</h2>
        {groups ? (
          <ul className="graph-list">
            {groups.map((g) => {
              const members = g.item_ids.filter((id) => shown.has(id)).map((id) => byId.get(id) as MapPaper);
              return members.length > 0 && (
                <li key={g.label} className="graph-list__group">
                  <h3 className="desk-label">{g.label} · {members.length}</h3>
                  <ul>{members.map(row)}</ul>
                </li>
              );
            })}
          </ul>
        ) : (
          <ul className="graph-list">{visible.map(row)}</ul>
        )}
      </section>
    </div>
  );
};

export default MapList;
