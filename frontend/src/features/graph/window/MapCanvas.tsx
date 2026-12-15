import React, { useCallback, useEffect, useRef, useState } from "react";
import cytoscape from "cytoscape";
import type { GraphMap } from "../../../api/graph";
import { buildZoteroSelectUri, tryOpenZoteroUri } from "../../../utils/zotero";
import { coloursFor, COLOUR_COUNT, type ColourTag } from "./colourTags";
import { arrows, edgeText, edgeTextShown, nodeLabel, nodeSize, textSize } from "./edgeText";
import { byAuthor, byYear, type Arrange, type Arrangement, type Point } from "./layouts";
import { layoutShape, neighbour, type Selection } from "./mapState";

interface Props {
  papers: GraphMap["papers"];
  links: GraphMap["links"];
  filled: string[];
  tags: ColourTag[];
  layout: Arrange;
  kept: Record<string, Point>;
  selection: Selection;
  onSelect(selection: Selection): void;
  onExpand(itemId: string): void;
  onKept(positions: Record<string, Point>): void;
}

/** Cytoscape cannot read CSS variables, so the tokens are read from the root at run time. */
interface Tokens { page: string; ink: string; ink2: string; ink3: string; rule: string; brass: string; sans: string; serif: string; tag: string[] }

function readTokens(): Tokens {
  const css = getComputedStyle(document.documentElement);
  const get = (name: string) => css.getPropertyValue(name).trim();
  return {
    page: get("--page"), ink: get("--ink"), ink2: get("--ink-2"), ink3: get("--ink-3"), rule: get("--rule"), brass: get("--brass-deep"),
    sans: get("--font-sans"), serif: get("--font-serif"),
    tag: Array.from({ length: COLOUR_COUNT }, (_, i) => get(`--tag-${i + 1}`)),
  };
}

function styleFor(t: Tokens): cytoscape.StylesheetJson {
  const line = (colour: string) => ({ "line-color": colour, "source-arrow-color": colour, "target-arrow-color": colour });
  return [
    {
      selector: "node",
      style: {
        "background-color": t.page, "border-width": 1.5, "border-color": t.ink, width: "data(size)", height: "data(size)",
        label: "data(label)", "font-family": t.serif, color: t.ink, "text-valign": "bottom", "text-halign": "center", "text-margin-y": 4,
        "text-events": "yes", "text-wrap": "none", "overlay-opacity": 0,
      },
    },
    { selector: "node.seed", style: { "background-color": t.ink } },
    { selector: "node.sel", style: { "border-width": 4 } },
    { selector: "node.mark", style: { "underlay-color": t.brass, "underlay-opacity": 0.6, "underlay-padding": 6 } },
    {
      selector: "edge",
      style: {
        // shortcut: lines are 1.5px with Cytoscape's own hit area, so a click needs care; the list and arrow keys also reach every line. Widen it if readers miss.
        "curve-style": "straight", width: 1.5, ...line(t.ink3), "source-arrow-shape": "data(toA)", "target-arrow-shape": "data(toB)",
        label: "data(text)", "font-family": t.sans, color: t.ink2, "text-rotation": "autorotate", "text-wrap": "none",
        "text-background-color": t.page, "text-background-opacity": 1, "text-background-padding": "2px", "text-events": "yes", "overlay-opacity": 0,
      },
    },
    { selector: "edge.hover, edge.sel", style: { width: 3, ...line(t.ink) } },
    { selector: "edge.far", style: { label: "" } },
  ] as unknown as cytoscape.StylesheetJson;
}

const KEYS = { ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right" } as const;
const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
// The border is drawn half outside the dot, so the dot reaches half the border width further.
const withinDot = (node: cytoscape.NodeSingular, at: Point) =>
  Math.hypot(at.x - node.position("x"), at.y - node.position("y")) <= (node.width() + node.numericStyle("border-width")) / 2;

const MapCanvas: React.FC<Props> = (props) => {
  const { papers, links, filled, tags, layout, selection } = props;
  const box = useRef<HTMLDivElement>(null);
  const overlay = useRef<HTMLCanvasElement>(null);
  const cyRef = useRef<cytoscape.Core | null>(null);
  const tokens = useRef<Tokens | null>(null);
  const arrangement = useRef<Arrangement | null>(null);
  const marker = useRef<string | null>(null);
  const laid = useRef<Arrange | null>(null); // the arrangement last drawn; null before the first
  const shape = useRef(""); // what that layout was made from
  const latest = useRef(props); // handlers outlive renders
  latest.current = props;
  const [announce, setAnnounce] = useState("");

  const draw = useCallback(() => {
    const cy = cyRef.current;
    const canvas = overlay.current;
    const t = tokens.current;
    const ctx = canvas?.getContext("2d");
    if (!cy || !canvas || !t || !ctx) return;
    const dpr = window.devicePixelRatio || 1;
    const [w, h] = [canvas.clientWidth, canvas.clientHeight];
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const { x: panX, y: panY } = cy.pan();
    const zoom = cy.zoom();
    const arr = arrangement.current;
    ctx.font = `12px ${t.sans}`;
    ctx.fillStyle = t.ink3;
    ctx.strokeStyle = t.rule;
    ctx.lineWidth = 1;
    ctx.textBaseline = "middle";
    if (arr) {
      ctx.textAlign = "center";
      for (const c of arr.columns) {
        const x = Math.round(c.x * zoom + panX) + 0.5;
        ctx.beginPath();
        ctx.moveTo(x, 24);
        ctx.lineTo(x, h);
        ctx.stroke();
        ctx.fillText(c.label, x, 12);
      }
      ctx.textAlign = "left";
      arr.rows.forEach((row, i) => {
        if (i > 0) {
          const y = Math.round((row.y - 56) * zoom + panY) + 0.5;
          ctx.beginPath();
          ctx.moveTo(0, y);
          ctx.lineTo(w, y);
          ctx.stroke();
        }
        ctx.fillText(`${row.label} · ${arr.groups[i].item_ids.length}`, 8, (row.y - 40) * zoom + panY);
      });
    }
    // Colour circles are 8px across at every zoom, ringed in ink so the pale ones show.
    const byId = new Map(latest.current.papers.map((p) => [p.item_id, p]));
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = t.ink;
    cy.nodes().forEach((n) => {
      const paper = byId.get(n.id());
      if (!paper) return;
      const at = n.renderedPosition();
      const edge = at.x + (n.width() / 2) * zoom;
      coloursFor(latest.current.tags, paper.attributes).forEach((colour, i) => {
        ctx.beginPath();
        ctx.arc(edge + 8 + i * 10, at.y, 3.25, 0, Math.PI * 2);
        ctx.fillStyle = t.tag[colour];
        ctx.fill();
        ctx.stroke();
      });
    });
  }, []);

  // Everything that depends on the selection, the starting papers, the marker or the zoom, set again after any change.
  const restyle = useCallback(() => {
    const cy = cyRef.current;
    if (!cy) return;
    const { filled: start, selection: chosen } = latest.current;
    cy.batch(() => {
      cy.nodes().forEach((n) => {
        n.toggleClass("seed", start.includes(n.id()));
        n.toggleClass("sel", !!chosen && "paper" in chosen && chosen.paper === n.id());
        n.toggleClass("mark", marker.current === n.id());
      });
      const shown = edgeTextShown(cy.zoom());
      cy.edges().forEach((e) => {
        e.toggleClass("sel", !!chosen && "link" in chosen && e.id() === chosen.link.join("|"));
        e.toggleClass("far", !shown);
      });
      cy.elements().style("font-size", textSize(cy.zoom()));
    });
  }, []);

  useEffect(() => {
    const cy = cytoscape({ container: box.current, elements: [], style: styleFor((tokens.current = readTokens())), minZoom: 0.2, maxZoom: 3, boxSelectionEnabled: false, autounselectify: true });
    cyRef.current = cy;
    laid.current = null;
    shape.current = "";
    const element = box.current as HTMLDivElement;
    const title = (text: string) => { if (element.title !== text) element.title = text; };

    cy.on("render", draw);
    cy.on("zoom", restyle);
    cy.on("mouseover", "node, edge", () => { element.style.cursor = "pointer"; });
    cy.on("mouseout", "node, edge", () => { element.style.cursor = ""; title(""); });
    cy.on("mouseover", "edge", (e) => e.target.addClass("hover"));
    cy.on("mouseout", "edge", (e) => e.target.removeClass("hover"));
    cy.on("mousemove", "node", (e) => title(withinDot(e.target, e.position) ? "" : "Show in Zotero"));
    cy.on("dragfree", "node", () => {
      if (latest.current.layout !== "connection") return;
      latest.current.onKept(Object.fromEntries(cy.nodes().map((n) => [n.id(), { ...n.position() }])));
    });
    cy.on("onetap", "node", (e) => {
      element.focus();
      const paper = latest.current.papers.find((p) => p.item_id === e.target.id());
      if (!paper) return;
      if (withinDot(e.target, e.position)) latest.current.onSelect({ paper: paper.item_id });
      else tryOpenZoteroUri(buildZoteroSelectUri(paper.item_key, paper.group_id));
    });
    cy.on("dbltap", "node", (e) => withinDot(e.target, e.position) && latest.current.onExpand(e.target.id()));
    cy.on("onetap", "edge", (e) => {
      element.focus();
      const [a, b] = [e.target.source().id(), e.target.target().id()];
      latest.current.onSelect({ link: [a, b] });
    });
    cy.on("onetap", (e) => {
      if (e.target !== cy) return;
      element.focus();
      latest.current.onSelect(null);
    });

    // The colours follow the theme, which SettingsProvider sets after this effect has run.
    const theme = new MutationObserver(() => {
      cy.style(styleFor((tokens.current = readTokens())));
      restyle();
      draw();
    });
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const size = new ResizeObserver(() => cy.resize());
    size.observe(element);
    return () => {
      theme.disconnect();
      size.disconnect();
      cy.destroy();
      cyRef.current = null;
    };
  }, [draw, restyle]);

  // Papers, links and arrangement: update the one instance in place.
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    const ids = new Set(papers.map((p) => p.item_id));
    const drawn = links.filter((l) => ids.has(l.a) && ids.has(l.b));
    const count = new Map<string, number>();
    for (const l of drawn) for (const id of [l.a, l.b]) count.set(id, (count.get(id) ?? 0) + 1);
    const edgeIds = new Set(drawn.map((l) => `${l.a}|${l.b}`));
    cy.batch(() => {
      cy.nodes().filter((n) => !ids.has(n.id())).remove();
      cy.edges().filter((e) => !edgeIds.has(e.id())).remove();
      for (const p of papers) {
        const data = { id: p.item_id, label: nodeLabel(p), size: nodeSize(count.get(p.item_id) ?? 0) };
        const node = cy.getElementById(p.item_id);
        if (node.empty()) cy.add({ group: "nodes", data });
        else node.data(data);
      }
      for (const l of drawn) {
        const { toA, toB } = arrows(l.reasons);
        const data = { id: `${l.a}|${l.b}`, source: l.a, target: l.b, text: edgeText(l.reasons), toA: toA ? "triangle" : "none", toB: toB ? "triangle" : "none" };
        const edge = cy.getElementById(data.id);
        if (edge.empty()) cy.add({ group: "edges", data });
        else edge.data(data);
      }
    });
    restyle();
    cy.autoungrabify(layout !== "connection");
    const now = layoutShape([...ids], [...edgeIds], layout);
    if (!papers.length) {
      // The nodes are gone: labels must not stay drawn, and the same papers coming back must be laid out again, not skipped as unchanged.
      arrangement.current = null;
      shape.current = "";
      return;
    }
    if (now === shape.current) return; // only data and classes changed: keep the reader's pan and zoom
    shape.current = now;

    const animate = laid.current !== null && laid.current !== layout && !reducedMotion();
    laid.current = layout;
    const preset = (positions: Record<string, Point>) =>
      cy.layout({ name: "preset", positions, animate, animationDuration: 400, fit: true, padding: 48 } as cytoscape.LayoutOptions).run();
    const arr = layout === "year" ? byYear(papers) : layout === "author" ? byAuthor(papers) : null;
    arrangement.current = arr;
    if (arr) {
      preset(arr.positions);
      return;
    }

    const kept = latest.current.kept;
    const nodes = cy.nodes().toArray();
    if (nodes.every((n) => !!kept[n.id()])) {
      preset(kept);
      return;
    }

    // shortcut: no animation when returning to By connection with some papers unkept, the force layout is not animated; upgrade if that jump is noticed.
    // Papers with a known place stay put; the rest start on a circle around them, then the force layout settles them.
    const placed = nodes.filter((n) => !!kept[n.id()]);
    const rest = nodes.filter((n) => !kept[n.id()]);
    placed.forEach((n) => n.position(kept[n.id()]).lock());
    const centre = placed.length ? { x: placed.reduce((s, n) => s + n.position("x"), 0) / placed.length, y: placed.reduce((s, n) => s + n.position("y"), 0) / placed.length } : { x: 0, y: 0 };
    const reach = placed.reduce((m, n) => Math.max(m, Math.hypot(n.position("x") - centre.x, n.position("y") - centre.y)), 0);
    const radius = reach + Math.max(60, rest.length * 12);
    rest.forEach((n, i) => n.position({ x: centre.x + radius * Math.cos((2 * Math.PI * i) / rest.length), y: centre.y + radius * Math.sin((2 * Math.PI * i) / rest.length) }));
    const force = cy.layout({ name: "cose", animate: false, randomize: false, fit: true, padding: 48, nodeDimensionsIncludeLabels: true } as cytoscape.LayoutOptions);
    force.one("layoutstop", () => {
      cy.nodes().unlock(); // the placed ones were locked for the layout
      latest.current.onKept(Object.fromEntries(cy.nodes().map((n) => [n.id(), { ...n.position() }])));
    });
    force.run();
  }, [papers, links, layout, restyle]);

  // A paper chosen elsewhere (the list) becomes the place the arrow keys start from, so the marker goes first.
  useEffect(() => {
    marker.current = null;
  }, [selection]);
  useEffect(restyle, [filled, selection, restyle]);
  useEffect(draw, [tags, papers, draw]);

  function onKeyDown(e: React.KeyboardEvent) {
    const cy = cyRef.current;
    if (!cy) return;
    if (e.key === "Escape") {
      marker.current = null;
      restyle();
      props.onSelect(null);
      return;
    }
    const start = marker.current ?? (selection && "paper" in selection ? selection.paper : (filled.find((id) => papers.some((p) => p.item_id === id)) ?? papers[0]?.item_id));
    if (!start) return;
    if (e.key === "Enter") {
      if (marker.current) props.onSelect({ paper: marker.current });
      e.preventDefault();
      return;
    }
    const direction = KEYS[e.key as keyof typeof KEYS];
    if (!direction) return;
    e.preventDefault();
    const positions = Object.fromEntries(cy.nodes().map((n) => [n.id(), { ...n.position() }]));
    marker.current = neighbour(start, direction, positions, links) ?? start;
    restyle();
    const at = papers.find((p) => p.item_id === marker.current);
    if (at) setAnnounce(`${at.title}, ${nodeLabel(at)}`);
  }

  return (
    <div className="graph-canvas">
      <div
        ref={box}
        className="graph-canvas__map"
        tabIndex={0}
        role="application"
        aria-label={`Map of ${papers.length} papers. The list beside it holds the same papers and links.`}
        onKeyDown={onKeyDown}
      />
      <canvas ref={overlay} className="graph-canvas__overlay" aria-hidden="true" />
      <span className="sr-only" role="status" aria-live="polite">{announce}</span>
    </div>
  );
};

export default MapCanvas;
