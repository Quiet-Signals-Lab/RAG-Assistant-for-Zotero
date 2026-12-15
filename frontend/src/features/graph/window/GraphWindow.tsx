import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { useLocation, useSearchParams } from "react-router-dom";
import { deleteMap, getMap, listMaps, saveMap, type GraphMap, type SavedMap } from "../../../api/graph";
import RoomHeader from "../../../components/layout/RoomHeader";
import { useSettings } from "../../../contexts/SettingsContext";
import { getElectronAPI } from "../../../utils/electron";
import { parseGraphAction } from "../actions";
import Compare from "../Compare";
import { byAuthor, byYear, type Arrange, type Point } from "./layouts";
import type { ColourTag } from "./colourTags";
import { nodeLabel } from "./edgeText";
import { defaultSettings, droppedLine, expandMap, expandNote, hiddenPapers, loadMap, parseItems, rememberPositions, seenIn, type Kept, type Seen, type Selection } from "./mapState";
import MapCanvas from "./MapCanvas";
import MapList from "./MapList";
import MapSettingsPanel from "./MapSettings";
import { SaveButton, SavedMenu } from "./SavedMaps";
import { defaultName, goneLine, leftOutLine, missingLine, NOT_FOUND, openable, saveBody, startingPapers } from "./mapSaving";
import "../../../styles/layout.css";
import "../../../styles/graph-window.css";

const NO_MAP: GraphMap = { papers: [], links: [], shared: [], total: 0, limit: 0, missing: 0 };
const EMPTY = "Open a saved map from the menu above, or choose “Open map” on a paper in Search.";
const HELP = "Click a dot to select the paper, and double-click it to bring in its connections. Click a paper’s name to show it in Zotero. Arrow keys move along the links.";
const ARRANGE: { value: Arrange; label: string }[] = [
  { value: "connection", label: "By connection" },
  { value: "year", label: "By year" },
  { value: "author", label: "By author" },
];
const POSITIONS = "graph.positions";
const REMOVED = "Removed. You can undo it under Your corrections in Library.";

/** Whether what was selected is still on the map after it was loaded again. */
function stillThere(selection: Selection, map: GraphMap): boolean {
  if (!selection) return true;
  if ("paper" in selection) return map.papers.some((p) => p.item_id === selection.paper);
  const [a, b] = selection.link;
  return map.links.some((l) => l.a === a && l.b === b);
}

/** Positions a map was last left in. Storage can be blocked or hold something else: then the map is laid out afresh. */
function readKept(key: string): Record<string, Point> {
  try {
    const all = JSON.parse(localStorage.getItem(POSITIONS) ?? "{}") as Kept;
    const saved = all?.[key]?.positions;
    if (!saved || typeof saved !== "object") return {};
    return Object.fromEntries(Object.entries(saved).filter(([, p]) => Number.isFinite(p?.x) && Number.isFinite(p?.y)));
  } catch {
    return {};
  }
}

function writeKept(key: string, positions: Record<string, Point>) {
  try {
    const all = JSON.parse(localStorage.getItem(POSITIONS) ?? "{}");
    localStorage.setItem(POSITIONS, JSON.stringify(rememberPositions(all && typeof all === "object" ? all : {}, key, positions, Date.now())));
  } catch {
    /* blocked or full: the map is laid out afresh next time */
  }
}

const GraphWindow: React.FC = () => {
  const { loading } = useSettings();
  const { search } = useLocation();
  const [params, setParams] = useSearchParams();
  const mapId = params.get("map");
  // The saved map `?map=` asked for, once it is fetched. A saved map's papers are the base: nothing else names them.
  const [opened, setOpened] = useState<SavedMap | null>(null);
  const [maps, setMaps] = useState<SavedMap[]>([]);
  const [problem, setProblem] = useState("");
  const [saving, setSaving] = useState(false);
  const [left, setLeft] = useState(0); // papers of the open saved map that are no longer indexed; saving drops them
  const base = useMemo(() => (mapId ? (opened?.id === mapId ? opened.item_ids : []) : parseItems(search)), [search, mapId, opened]);
  const filled = useMemo(() => (mapId && opened?.id === mapId ? startingPapers(opened) : base), [mapId, opened, base]);
  const [expanded, setExpanded] = useState<string[]>([]);
  const [settings, setSettings] = useState(defaultSettings);
  const [tags, setTags] = useState<ColourTag[]>([]);
  const [seen, setSeen] = useState<Seen>({ key: "", years: null, collections: [] });
  const [layout, setLayout] = useState<Arrange>("connection");
  const [comparing, setComparing] = useState(false);
  const [map, setMap] = useState<GraphMap | null>(null);
  const [selection, setSelection] = useState<Selection>(null);
  const [note, setNote] = useState("");
  const [failure, setFailure] = useState("");
  const [saved, setSaved] = useState<{ id: string; name: string } | null>(null);
  const [reload, setReload] = useState(0);
  const key = saved?.id ?? base.join(",");
  const [kept, setKept] = useState<Record<string, Point>>({});
  const keptRef = useRef(kept);
  keptRef.current = kept;
  const keyRef = useRef(key);
  keyRef.current = key;
  // The key of a map changes when it is saved or opened; its positions are already in hand, so they are not read from storage again.
  const skipRead = useRef<string | null>(null);
  const statusRef = useRef<HTMLDivElement>(null);
  const compareRef = useRef<HTMLButtonElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  // Read inside the load, which must not run again when a paper is brought in: that updates the map itself.
  const expandedRef = useRef(expanded);
  expandedRef.current = expanded;
  const baseRef = useRef(base);
  baseRef.current = base;
  // Bumped whenever the map is replaced from outside a bring-in (a reload, another map): a reply to an older request is then dropped.
  const generation = useRef(0);

  useEffect(() => {
    generation.current += 1;
    if (loading) return;
    if (!base.length) {
      setMap(null);
      setFailure("");
      return;
    }
    let current = true;
    loadMap(getMap, base, expandedRef.current, settings).then(
      (m) => {
        if (!current) return;
        generation.current += 1;
        setMap(m);
        setSeen((prev) => seenIn(prev, base.join(","), m.papers));
        setFailure("");
        setSelection((s) => (stillThere(s, m) ? s : null));
      },
      (e) => {
        if (!current) return;
        setMap(null);
        setFailure(e instanceof Error ? e.message : "The map could not be loaded.");
      },
    );
    return () => {
      current = false;
    };
  }, [loading, base, settings, reload]);

  useEffect(() => {
    if (skipRead.current === key) {
      skipRead.current = null;
      return;
    }
    setKept(readKept(key));
  }, [key]);

  const moveTo = useCallback((next: string, positions: Record<string, Point>) => {
    writeKept(next, positions);
    if (next !== keyRef.current) skipRead.current = next;
    keptRef.current = positions;
    setKept(positions);
  }, []);

  const refreshMaps = useCallback(() => {
    listMaps().then((r) => setMaps(r.maps), () => undefined); // the menu keeps its last list
  }, []);
  useEffect(() => {
    if (!loading) refreshMaps();
  }, [loading, refreshMaps]);

  // Opening a saved map sets its own settings and colour tags in the same step that resets the rest, so nothing resets them afterwards.
  useEffect(() => {
    if (loading || !mapId) return;
    let current = true;
    listMaps().then(
      ({ maps: all }) => {
        if (!current) return;
        generation.current += 1;
        setMaps(all);
        const m = all.find((x) => x.id === mapId);
        expandedRef.current = [];
        setExpanded([]);
        setSelection(null);
        setMap(null);
        setFailure("");
        if (!m) {
          setOpened(null);
          setSaved(null);
          setProblem(NOT_FOUND);
          setNote("");
          return;
        }
        setProblem(openable(m) ? "" : goneLine(m.name));
        setNote(m.missing > 0 && openable(m) ? missingLine(m.missing) : "");
        setSettings({ ...defaultSettings(), ...m.settings, kinds: m.settings.kinds.length ? m.settings.kinds : defaultSettings().kinds }); // a map with no kinds would show no lines
        setTags(m.colour_tags);
        setLayout(m.layout);
        moveTo(m.id, m.positions);
        setSaved({ id: m.id, name: m.name });
        setLeft(m.missing);
        setOpened(m);
      },
      (e) => {
        if (current) setProblem(e instanceof Error ? e.message : "The saved maps could not be loaded.");
      },
    );
    return () => {
      current = false;
    };
  }, [loading, mapId, moveTo]);

  // A new map asked for from the main window replaces this one without asking.
  useEffect(() => {
    return getElectronAPI()?.onGraphAction((raw) => {
      const action = parseGraphAction(raw);
      if (action?.type !== "open" || !action.itemIds.length) return;
      const ids = parseItems(`?items=${action.itemIds.join(",")}`);
      if (ids.join(",") === baseRef.current.join(",")) return; // the same papers: nothing to replace
      generation.current += 1;
      expandedRef.current = [];
      setExpanded([]);
      setMap(null); // the old map must not stay on screen, or be saved under the new one, while the new one loads
      setSettings(defaultSettings());
      setTags([]);
      setSelection(null);
      setNote("");
      setProblem("");
      setSaved(null);
      setParams({ items: action.itemIds.join(",") });
    });
  }, [setParams]);

  const first = map?.papers.find((p) => p.item_id === filled[0]);
  const title = `Map${saved ? ` · ${saved.name}` : first ? ` · ${nodeLabel(first)}${filled.length > 1 ? ` and ${filled.length - 1} more` : ""}` : ""}`;
  useEffect(() => {
    document.title = title;
  }, [title]);

  // A single starting paper is never hidden; on a map opened from several, the years and the collection apply to all of them.
  const hidden = useMemo(() => (map ? hiddenPapers(map.papers, settings, filled.length === 1 ? filled[0] : null) : []), [map, settings, filled]);
  // What the reader selected goes when a filter hides it; the colour tags stay.
  useEffect(() => {
    if (!selection) return;
    const ids = "paper" in selection ? [selection.paper] : selection.link;
    if (ids.some((id) => hidden.includes(id))) setSelection(null);
  }, [hidden, selection]);
  const offered = seen.key === base.join(",") ? seen : null;
  const groups = useMemo(() => {
    if (!map || layout === "connection") return null;
    return (layout === "year" ? byYear(map.papers) : byAuthor(map.papers)).groups;
  }, [map, layout]);

  // Keyed on the ids: `hidden` is a new array whenever the selection changes, which must not redraw the map.
  const hiddenKey = hidden.join(",");
  const shownPapers = useMemo(() => {
    const gone = new Set(hiddenKey.split(","));
    return map ? map.papers.filter((p) => !gone.has(p.item_id)) : [];
  }, [map, hiddenKey]);
  const shownLinks = useMemo(() => {
    const ids = new Set(shownPapers.map((p) => p.item_id));
    return map ? map.links.filter((l) => ids.has(l.a) && ids.has(l.b)) : [];
  }, [map, shownPapers]);

  const onKept = useCallback(
    (positions: Record<string, Point>) => {
      const next = { ...keptRef.current, ...positions }; // papers filtered out keep where they were
      keptRef.current = next;
      setKept(next);
      writeKept(key, next);
    },
    [key],
  );

  const expand = useCallback(
    (itemId: string) => {
      if (!map) return;
      const before = map.papers.length;
      if (before >= map.limit) {
        setNote(expandNote(before, before, map.limit));
        return;
      }
      const taken = generation.current;
      expandMap(getMap, map, itemId, settings).then(
        (next) => {
          if (taken !== generation.current) return; // the map was replaced while this was out
          generation.current += 1; // another bring-in sent from the same map would undo this one
          const after = next.papers.length;
          if (after > before) {
            setMap(next);
            setExpanded((ids) => [...ids, itemId]);
          }
          setNote(expandNote(before, after, map.limit) || `Brought in ${after - before} connected ${after - before === 1 ? "paper" : "papers"}.`);
        },
        (e) => {
          if (taken === generation.current) setNote(e instanceof Error ? e.message : "Could not bring in its connections.");
        },
      );
    },
    [map, settings],
  );

  // A saved map is saved again under its own name; an unsaved one under the name it was given. A failure leaves everything as it was.
  const save = useCallback(
    async (name: string | null): Promise<boolean> => {
      if (!map) return false;
      const id = saved?.id ?? crypto.randomUUID();
      const title = name ?? saved?.name ?? "";
      setSaving(true);
      try {
        const row = await saveMap(id, saveBody(title, map.papers.map((p) => p.item_id), filled, settings, tags, layout, keptRef.current));
        moveTo(id, keptRef.current);
        setSaved({ id, name: row.name });
        setNote(`Saved as “${row.name}”.${saved && left > 0 ? ` ${leftOutLine(left)}` : ""}`);
        setLeft(0);
        refreshMaps();
        return true;
      } catch (e) {
        setNote(e instanceof Error ? e.message : "The map could not be saved.");
        return false;
      } finally {
        setSaving(false);
      }
    },
    [map, saved, left, filled, settings, tags, layout, moveTo, refreshMaps],
  );

  const remove = useCallback(async () => {
    if (!saved) return;
    try {
      await deleteMap(saved.id);
      moveTo(base.join(","), keptRef.current); // the map stays on screen, unsaved
      setNote(`Deleted “${saved.name}”. The map is still here, unsaved.`);
      setSaved(null);
      refreshMaps();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "The map could not be deleted.");
    }
  }, [saved, base, moveTo, refreshMaps]);

  const changed = useCallback(() => {
    setNote(REMOVED);
    setReload((n) => n + 1);
    statusRef.current?.focus(); // the line that was selected may be gone
  }, []);

  if (loading) return null; // the settings come first, as in the main window

  return (
    <div className="graph-window">
      <RoomHeader title="Map">
        <h1 ref={titleRef} className="graph-window__title" tabIndex={-1}>{title}</h1>
        <div className="segmented" role="group" aria-label="Arrange">
          {ARRANGE.map((a) => (
            <button key={a.value} type="button" aria-pressed={layout === a.value} onClick={() => setLayout(a.value)}>{a.label}</button>
          ))}
        </div>
        <button ref={compareRef} type="button" className="btn" data-compare disabled={!map} onClick={() => setComparing(true)}>Compare</button>
        <div className="graph-window__saved">
          <SavedMenu maps={maps} openId={saved?.id ?? null} openName={saved?.name ?? ""} onOpen={(id) => setParams({ map: id })} onDelete={remove} />
          <SaveButton saved={!!saved} resetKey={`${saved?.id ?? ""}|${key}`} disabled={!map} busy={saving} suggested={defaultName(title)} onSave={save} />
        </div>
      </RoomHeader>
      {comparing && map ? (
        <main className="graph-window__compare">
          <Compare
            itemIds={shownPapers.map((p) => p.item_id)}
            title={title.replace(/^Map( · )?/, "") || "this map"}
            onClose={() => {
              flushSync(() => setComparing(false));
              (compareRef.current && !compareRef.current.disabled ? compareRef.current : titleRef.current)?.focus();
            }}
          />
        </main>
      ) : (
      <div className="graph-window__body">
        <aside className="graph-window__left" aria-label="Map settings">
          {base.length > 0 && (
            <MapSettingsPanel
              map={map ?? NO_MAP}
              mapKey={key}
              hidden={hidden}
              settings={settings}
              years={offered?.years ?? null}
              collections={offered?.collections ?? []}
              tags={tags}
              onSettings={setSettings}
              onTags={setTags}
            />
          )}
        </aside>
        <main className="graph-window__centre">
          {map && (
            <MapCanvas
              papers={shownPapers}
              links={shownLinks}
              filled={filled}
              tags={tags}
              layout={layout}
              kept={kept}
              selection={selection}
              onSelect={setSelection}
              onExpand={expand}
              onKept={onKept}
            />
          )}
          <p className="graph-window__help">{HELP}</p>
          <div className="graph-window__status" role="status" aria-live="polite" tabIndex={-1} ref={statusRef}>{note}</div>
        </main>
        <aside className="graph-window__right" aria-label="Papers on this map">
          {!base.length && !problem && <p className="graph-window__message">{EMPTY}</p>}
          {problem && <p className="graph-window__message desk-notice desk-notice--error" role="alert">{problem}</p>}
          {failure && <p className="graph-window__message desk-notice desk-notice--error" role="alert">{failure}</p>}
          {map && map.missing > 0 && <p className="graph-window__message" role="status">{droppedLine(map.missing)}</p>}
          {base.length > 0 && !map && !failure && <p className="graph-window__wait">Loading the map…</p>}
          {map && (
            <MapList
              map={map}
              hidden={hidden}
              groups={groups}
              tags={tags}
              selection={selection}
              onSelect={setSelection}
              onExpand={expand}
              onChanged={changed}
            />
          )}
        </aside>
      </div>
      )}
    </div>
  );
};

export default GraphWindow;
