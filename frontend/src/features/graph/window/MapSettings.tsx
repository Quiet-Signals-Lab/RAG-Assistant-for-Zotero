import React, { useEffect, useRef, useState } from "react";
import { readMapRequest, type GraphMap } from "../../../api/graph";
import { addState, addTag, choices, removeTag, type ColourTag } from "./colourTags";
import { LINK_KINDS } from "./edgeText";
import { countLines, countLinks, countPapers, mergeReply, parseYear, toggleKind, type MapSettings } from "./mapState";

interface Props {
  map: GraphMap;
  /** Names the map that is open: an answer that arrives after another map opened is dropped. */
  mapKey: string;
  hidden: string[];
  settings: MapSettings;
  years: [number, number] | null;
  collections: string[];
  tags: ColourTag[];
  onSettings(settings: MapSettings): void;
  onTags(tags: ColourTag[]): void;
}

const LIMIT_LINES = {
  full: "A map shows eight colour tags at most.",
  none: "No two papers on this map share a tag, a collection or an author.",
  used: "Every tag, collection and author the papers share is already in use.",
};

/** A menu that opens in place: a disclosure with real buttons, which a focused select is not (an arrow key would choose). */
const Menu: React.FC<{ label: string; children(close: () => void): React.ReactNode }> = ({ label, children }) => {
  const ref = useRef<HTMLDetailsElement>(null);
  const close = () => {
    if (ref.current) ref.current.open = false;
    ref.current?.querySelector("summary")?.focus(); // the button pressed is hidden with the menu
  };
  return (
    <details className="graph-menu" ref={ref}>
      <summary>{label}</summary>
      <div className="graph-menu__items map-settings__menu">{children(close)}</div>
    </details>
  );
};

const YearField: React.FC<{ label: "From" | "To"; value: number | null; years: [number, number] | null; onEdit(): void; onCommit(value: number | null): boolean }> = ({ label, value, years, onEdit, onCommit }) => {
  const [text, setText] = useState(value === null ? "" : String(value));
  useEffect(() => setText(value === null ? "" : String(value)), [value]);
  function commit() {
    onEdit();
    const parsed = parseYear(text, years, label === "From" ? "from" : "to");
    // a typed year that is not one, or that crosses the other bound, goes back to what applies
    if (parsed === undefined || (parsed !== value && !onCommit(parsed))) setText(value === null ? "" : String(value));
    else setText(parsed === null ? "" : String(parsed));
  }
  return (
    <label className="map-settings__year">
      <span className="desk-label">{label}</span>
      <input
        type="number"
        inputMode="numeric"
        min={years?.[0]}
        max={years?.[1]}
        placeholder={years ? String(label === "From" ? years[0] : years[1]) : undefined}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          onEdit();
        }}
        onBlur={commit}
        onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), commit())}
      />
    </label>
  );
};

const MapSettingsPanel: React.FC<Props> = ({ map, mapKey, hidden, settings, years, collections, tags, onSettings, onTags }) => {
  const heading = useRef<HTMLHeadingElement>(null);
  const addRef = useRef<HTMLDivElement>(null);
  const tagsRef = useRef<HTMLUListElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [focusTags, setFocusTags] = useState(false);
  const [yearNote, setYearNote] = useState("");
  const [text, setText] = useState("");
  const [pending, setPending] = useState(false);
  const [said, setSaid] = useState("");
  const refocus = useRef(false);
  const latest = useRef({ settings, mapKey });
  latest.current = { settings, mapKey };

  // The button pressed is gone with the menu or the row, so focus goes to what is left to press.
  useEffect(() => {
    if (!focusTags) return;
    setFocusTags(false);
    const remove = tagsRef.current?.querySelectorAll<HTMLElement>("button");
    (addRef.current?.querySelector<HTMLElement>("summary") ?? remove?.[remove.length - 1] ?? heading.current)?.focus();
  }, [focusTags]);

  useEffect(() => {
    if (!pending && refocus.current) {
      refocus.current = false;
      input.current?.focus();
    }
  }, [pending]);

  const state = addState(map.shared, tags);
  const groups = choices(map.shared, tags);

  function setYear(which: "year_from" | "year_to", value: number | null): boolean {
    const [from, to] = which === "year_from" ? [value, settings.year_to] : [settings.year_from, value];
    if (from !== null && to !== null && from > to) {
      setYearNote("“From” cannot be later than “To”.");
      return false;
    }
    setYearNote("");
    onSettings({ ...settings, [which]: value });
    return true;
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const asked = text.trim();
    if (!asked || pending) return;
    refocus.current = document.activeElement === input.current;
    const submitted = { settings, mapKey };
    setPending(true);
    setSaid("");
    try {
      const reply = await readMapRequest({ text: asked, kinds: LINK_KINDS.map((k) => ({ id: k.kind, label: k.label })), collections, settings });
      if (latest.current.mapKey !== submitted.mapKey) return; // another map opened meanwhile: the answer was for the old one
      if (reply.changed) {
        const merged = mergeReply(submitted.settings, reply.settings, latest.current.settings);
        if (merged !== latest.current.settings) onSettings(merged);
      }
      setSaid(reply.message);
    } catch (err) {
      setSaid(err instanceof Error ? err.message : "The request could not be read.");
    } finally {
      setPending(false);
    }
  }

  const lines = countLines(map.papers.length, map.total, map.limit, hidden.length);
  return (
    <div className="map-settings">
      <section aria-labelledby="map-tags-heading">
        <h2 id="map-tags-heading" className="desk-label" tabIndex={-1} ref={heading}>Colour tags</h2>
        {tags.length === 0 ? (
          <p className="graph-list__hint">None yet. Add one to mark the papers that share a tag, a collection or an author.</p>
        ) : (
          <ul className="map-settings__tags" ref={tagsRef}>
            {tags.map((t) => (
              <li key={`${t.kind}:${t.name}`}>
                <span className="colour-tag" style={{ background: `var(--tag-${t.colour + 1})` }} aria-hidden="true" />
                <span className="map-settings__tagname">{t.name} · {countPapers(map.papers, hidden, t)}</span>
                <button
                  type="button"
                  className="link-button"
                  aria-label={`Remove colour tag ${t.name}`}
                  onClick={() => {
                    onTags(removeTag(tags, t.kind, t.name));
                    setFocusTags(true);
                  }}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
        <div ref={addRef}>
          {state === "ok" ? (
            <Menu label="Add colour tag…">
              {(close) =>
                groups.map((g) => (
                  <div key={g.kind} role="group" aria-label={g.label} className="map-settings__group">
                    <h3 className="desk-label">{g.label}</h3>
                    {g.options.map((o) => (
                      <button
                        key={o.name}
                        type="button"
                        className="btn"
                        onClick={() => {
                          onTags(addTag(tags, g.kind, o.name));
                          close();
                          setFocusTags(true);
                        }}
                      >
                        {o.name} · {o.count}
                      </button>
                    ))}
                  </div>
                ))
              }
            </Menu>
          ) : (
            <>
              <button type="button" className="btn" disabled aria-describedby="map-tags-limit">Add colour tag…</button>
              <p id="map-tags-limit" className="graph-list__hint">{LIMIT_LINES[state]}</p>
            </>
          )}
        </div>
      </section>

      <section aria-labelledby="map-kinds-heading">
        <h2 id="map-kinds-heading" className="desk-label">Show links</h2>
        {LINK_KINDS.map((k) => {
          const on = settings.kinds.includes(k.kind);
          return (
            <label key={k.kind} className="map-settings__check">
              <input type="checkbox" checked={on} onChange={() => onSettings({ ...settings, kinds: toggleKind(settings.kinds, k.kind) })} />
              <span>{k.label}{on ? ` · ${countLinks(map.links, hidden, k.kind)}` : ""}</span>
            </label>
          );
        })}
      </section>

      <section aria-labelledby="map-narrow-heading">
        <h2 id="map-narrow-heading" className="desk-label">Narrow</h2>
        <div className="map-settings__years">
          <YearField label="From" value={settings.year_from} years={years} onEdit={() => setYearNote("")} onCommit={(v) => setYear("year_from", v)} />
          <YearField label="To" value={settings.year_to} years={years} onEdit={() => setYearNote("")} onCommit={(v) => setYear("year_to", v)} />
        </div>
        {yearNote && <p className="graph-list__hint" role="status">{yearNote}</p>}
        <span className="desk-label">Collection</span>
        {collections.length === 0 ? (
          <button type="button" className="btn" disabled>Any collection</button>
        ) : (
          <Menu label={settings.collection ?? "Any collection"}>
            {(close) =>
              [null, ...collections].map((c) => (
                <button
                  key={c ?? ""}
                  type="button"
                  className="btn"
                  aria-pressed={settings.collection === c}
                  onClick={() => {
                    if (settings.collection !== c) onSettings({ ...settings, collection: c });
                    close();
                  }}
                >
                  {c ?? "Any collection"}
                </button>
              ))
            }
          </Menu>
        )}
      </section>

      <section aria-labelledby="map-ask-heading">
        <h2 id="map-ask-heading" className="desk-label">Describe what to show</h2>
        <form className="map-settings__ask" onSubmit={submit}>
          <input
            ref={input}
            type="text"
            aria-label="Describe what to show"
            placeholder="for example: only citations after 2018"
            value={text}
            disabled={pending}
            onChange={(e) => setText(e.target.value)}
          />
          <button type="submit" className="btn btn--primary" disabled={pending || !text.trim()}>{pending ? "Reading…" : "Apply"}</button>
        </form>
        <p className="graph-list__hint" role="status" aria-live="polite">{said}</p>
      </section>

      {lines.map((l) => <p key={l} className="graph-list__hint">{l}</p>)}
    </div>
  );
};

export default MapSettingsPanel;
