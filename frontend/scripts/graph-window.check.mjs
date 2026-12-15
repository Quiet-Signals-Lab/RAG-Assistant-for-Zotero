// Assert-based checks for the map window's pure helpers. Run: npm test (in frontend/).
import assert from "node:assert/strict";
import { authorRows, byAuthor, byYear } from "../src/features/graph/window/layouts.ts";
import { arrows, edgeText, edgeTextShown, linkLine, nodeLabel, nodeSize, reasonLine, textSize } from "../src/features/graph/window/edgeText.ts";
import { addState, addTag, choices, coloursFor, removeTag } from "../src/features/graph/window/colourTags.ts";
import { defaultName, goneLine, leftOutLine, missingLine, openable, optionLine, saveBody, startingPapers } from "../src/features/graph/window/mapSaving.ts";
import { parseGraphAction } from "../src/features/graph/actions.ts";
import { mergeReply, countLines, countLinks, countPapers, defaultSettings, droppedLine, expandNote, expandMap, hiddenPapers, loadMap, mapBody, layoutShape, neighbour, parseItems, rememberPositions, parseYear, seenIn, toggleKind } from "../src/features/graph/window/mapState.ts";

// --- Arrangements
const DSM = "Da San Martino, G.", NAKOV = "Nakov, P.", BARRON = "Barrón-Cedeño, A.";
const P = (item_id, year, ...authors) => ({ item_id, year, authors });
const papers = [
  P("a", 2020, DSM, NAKOV), P("b", 2019, DSM, NAKOV), P("c", 2019, BARRON, DSM), P("d", 2021, "Yu, S.", DSM),
  P("e", 1997, "Hochreiter, S."), P("f", 2017, "Rashkin, H."), P("g", 2019, "Devlin, J."), P("h", 2019, "Liu, Y."),
  P("i", 2020, "Jurkiewicz, D."), P("j", null, NAKOV, BARRON), P("k", 2018, NAKOV),
];

// By year: one column per year, oldest left, empty years left out, papers with no year last
const year = byYear(papers);
assert.deepEqual(year.columns, [
  { label: "1997", x: 0 }, { label: "2017", x: 180 }, { label: "2018", x: 360 }, { label: "2019", x: 540 },
  { label: "2020", x: 720 }, { label: "2021", x: 900 }, { label: "No year", x: 1080 },
]);
assert.deepEqual(year.rows, []);
assert.deepEqual(year.groups[3], { label: "2019", item_ids: ["b", "c", "g", "h"] });
assert.deepEqual([year.positions.b, year.positions.h, year.positions.a, year.positions.j],
  [{ x: 540, y: 0 }, { x: 540, y: 192 }, { x: 720, y: 0 }, { x: 1080, y: 0 }]);
assert.equal(Object.keys(year.positions).length, papers.length);

// By author: greedy rows, each paper in exactly one
assert.deepEqual(authorRows(papers), [
  { label: DSM, item_ids: ["b", "c", "a", "d"] },
  { label: NAKOV, item_ids: ["k", "j"] },
  { label: "Other authors", item_ids: ["e", "f", "g", "h", "i"] },
]);
// Barrón-Cedeño has two papers on the map, but both sit in other rows: no row of their own
assert.ok(!authorRows(papers).some((r) => r.label === BARRON));
// a tie goes to the name that sorts first; with nobody on two papers everyone is in "Other authors"
assert.deepEqual(authorRows([P("1", 2001, "Zed, A."), P("2", 2002, "Zed, A.", "Abel, B."), P("3", 2003, "Abel, B.")]).map((r) => r.label),
  ["Abel, B.", "Other authors"]);
assert.deepEqual(authorRows([P("1", 2001, "Zed, A."), P("2", null)]), [{ label: "Other authors", item_ids: ["1", "2"] }]);
assert.deepEqual(authorRows([]), []);

const author = byAuthor(papers);
assert.deepEqual(author.columns, year.columns);
assert.deepEqual(author.rows, [{ label: DSM, y: 0 }, { label: NAKOV, y: 160 }, { label: "Other authors", y: 256 }]);
assert.deepEqual([author.positions.b, author.positions.c, author.positions.a, author.positions.d],
  [{ x: 540, y: 0 }, { x: 540, y: 64 }, { x: 720, y: 0 }, { x: 900, y: 0 }]);
assert.deepEqual([author.positions.k, author.positions.j], [{ x: 360, y: 160 }, { x: 1080, y: 160 }]);
assert.deepEqual([author.positions.g, author.positions.h, author.positions.i], [{ x: 540, y: 256 }, { x: 540, y: 320 }, { x: 720, y: 256 }]);
assert.deepEqual(author.groups, authorRows(papers));
assert.deepEqual(byAuthor([]), { positions: {}, columns: [], rows: [], groups: [] });

// --- Text on a line: nothing for a citation, two reasons then a count, in the order the kinds are listed
assert.equal(edgeText([{ kind: "cites", direction: "out" }]), "");
assert.equal(edgeText([{ kind: "similar" }, { kind: "similar" }]), "similar passages");
assert.equal(edgeText([{ kind: "author", detail: "Nakov, P." }, { kind: "cites", direction: "in" }, { kind: "tag", detail: "bert" }]),
  "tag: bert · author: Nakov, P.");
assert.equal(edgeText([{ kind: "method", detail: "BERT fine-tuning" }, { kind: "author", detail: "Nakov, P." }, { kind: "tag", detail: "bert" }]),
  "tag: bert · author: Nakov, P. · +1");
assert.equal(edgeText([{ kind: "related", detail: "" }, { kind: "method", detail: "BERT fine-tuning" }]), "related in Zotero · method: BERT fine-tuning");
const long = edgeText([{ kind: "tag", detail: "Computer Science - Computation and Language" }]);
assert.equal(long, "tag: Computer Science - Computa…");
assert.equal(long.length, 32);
assert.deepEqual(arrows([{ kind: "cites", direction: "out" }, { kind: "similar" }]), { toA: false, toB: true });
assert.deepEqual(arrows([{ kind: "cites", direction: "in" }, { kind: "cites", direction: "out" }]), { toA: true, toB: true });
assert.deepEqual(arrows([{ kind: "tag", detail: "bert" }]), { toA: false, toB: false });
const both = [{ kind: "cites", direction: "out" }, { kind: "similar" }];
assert.equal(linkLine(both, true), "cited · similar passages");
assert.equal(linkLine(both, false), "cites this · similar passages");
assert.equal(linkLine([{ kind: "tag", detail: "bert" }], true), "tag: bert");
assert.equal(reasonLine({ kind: "cites", direction: "out" }, "Yu 2021", "Devlin 2019"), "Yu 2021 cites Devlin 2019");
assert.equal(reasonLine({ kind: "cites", direction: "in" }, "Yu 2021", "Devlin 2019"), "Devlin 2019 cites Yu 2021");
assert.equal(reasonLine({ kind: "tag", detail: "bert" }, "A", "B"), "tag: bert");
assert.equal(nodeLabel({ title: "SemEval-2020 Task 11", year: 2020, authors: [DSM, NAKOV] }), "Da San Martino 2020");
assert.equal(nodeLabel({ title: "T", year: null, authors: ["UNESCO"] }), "UNESCO");
assert.equal(nodeLabel({ title: "A very long title about propaganda detection", year: 2020, authors: [] }), "A very long title about…");
assert.deepEqual([nodeSize(0), nodeSize(3), nodeSize(40)], [14, 20, 30]);
// text is drawn at 12 screen pixels or more at every zoom, and text on lines goes when zoomed far out
assert.deepEqual([textSize(2), textSize(1), textSize(0.5)], [12, 12, 24]);
assert.deepEqual([edgeTextShown(0.6), edgeTextShown(0.59)], [true, false]);

// --- Colour tags: the next free colour, a tag and a collection of one name are two tags, eight at most
let tags = addTag(addTag([], "tag", "bert"), "author", NAKOV);
assert.deepEqual(tags, [{ kind: "tag", name: "bert", colour: 0 }, { kind: "author", name: NAKOV, colour: 1 }]);
assert.equal(addTag(tags, "tag", "bert"), tags);
tags = addTag(removeTag(tags, "tag", "bert"), "collection", "bert");
assert.deepEqual(tags, [{ kind: "author", name: NAKOV, colour: 1 }, { kind: "collection", name: "bert", colour: 0 }]);
assert.deepEqual(coloursFor(tags, [{ kind: "tag", name: "bert" }, { kind: "collection", name: "bert" }, { kind: "author", name: NAKOV }]), [1, 0]);
assert.deepEqual(coloursFor(tags, [{ kind: "tag", name: "bert" }]), []);
let eight = [];
for (let n = 0; n < 9; n += 1) eight = addTag(eight, "tag", `t${n}`);
assert.deepEqual(eight.map((t) => t.colour), [0, 1, 2, 3, 4, 5, 6, 7]);
const shared = [
  { kind: "author", name: NAKOV, item_ids: ["a", "b", "j"] }, { kind: "method", name: "BERT fine-tuning", item_ids: ["a", "i"] },
  { kind: "tag", name: "bert", item_ids: ["a", "b"] }, { kind: "tag", name: "nlp", item_ids: ["a", "b", "c"] },
];
assert.deepEqual(choices(shared, [{ kind: "tag", name: "bert", colour: 0 }]), [
  { kind: "tag", label: "Tags", options: [{ name: "nlp", count: 3 }] },
  { kind: "author", label: "Authors", options: [{ name: NAKOV, count: 3 }] },
  { kind: "method", label: "Methods", options: [{ name: "BERT fine-tuning", count: 2 }] },
]);

// --- The map's state
assert.deepEqual(defaultSettings(), { kinds: ["cites", "similar"], year_from: null, year_to: null, collection: null });
const calls = [];
const fake = async (body) => {
  calls.push(body);
  const ids = body.expand === "2" ? [...body.item_ids, "3"] : body.item_ids.length === 1 ? ["1", "2"] : body.item_ids;
  return { papers: ids.map((item_id) => ({ item_id })), total: ids.length, limit: 60 };
};
const s = { ...defaultSettings(), year_from: 2019 };
// papers brought in by a double-click are brought in again after a settings change; one that is gone is skipped
const loaded = await loadMap(fake, ["1"], ["2", "9"], s);
assert.deepEqual(loaded.papers.map((p) => p.item_id), ["1", "2", "3"]);
assert.deepEqual(calls, [{ item_ids: ["1"], kinds: ["cites", "similar"], year_from: 2019 },
  { item_ids: ["1", "2"], kinds: ["cites", "similar"], year_from: 2019, expand: "2" }]);
// the count of papers the store did not have survives a bring-in and a reload that replays one
const counted = async (body) => ({ papers: body.item_ids.map((item_id) => ({ item_id })), missing: body.expand ? 0 : 2 });
assert.equal((await loadMap(counted, ["1", "2"], [], s)).missing, 2);
assert.equal((await loadMap(counted, ["1", "2"], ["2"], s)).missing, 2);
assert.equal((await expandMap(counted, { papers: [{ item_id: "1" }], missing: 1 }, "1", s)).missing, 1);
assert.equal(droppedLine(0), "");
assert.equal(droppedLine(1), "1 paper could not be shown: it is not in the connection store yet.");
assert.equal(droppedLine(2), "2 papers could not be shown: they are not in the connection store yet.");
assert.deepEqual(mapBody(["4"], { kinds: ["tag"], year_from: null, year_to: 2010, collection: "Thesis" }),
  { item_ids: ["4"], kinds: ["tag"], year_to: 2010, collection: "Thesis" });
const shown = [
  { item_id: "1", year: 1997, attributes: [] }, { item_id: "2", year: 2020, attributes: [{ kind: "collection", name: "Thesis" }] },
  { item_id: "3", year: null, attributes: [{ kind: "tag", name: "Thesis" }] }, { item_id: "4", year: 2018, attributes: [] },
];
assert.deepEqual(hiddenPapers(shown, defaultSettings(), null), []);
assert.deepEqual(hiddenPapers(shown, { ...defaultSettings(), year_from: 2018, year_to: 2020 }, null), ["1", "3"]);
assert.deepEqual(hiddenPapers(shown, { ...defaultSettings(), year_from: 2018, collection: "Thesis" }, "1"), ["3", "4"]);
assert.equal(expandNote(60, 60, 60), "This map is full. A map holds 60 papers at most.");
assert.equal(expandNote(12, 12, 60), "No more connected papers to bring in for this one.");
assert.equal(expandNote(55, 60, 60), "Brought in 5. The map is now full: it holds 60 papers at most.");
assert.equal(expandNote(12, 20, 60), "");
// arrow keys: the nearest linked paper within 45° of the arrow's direction
const at = { m: { x: 0, y: 0 }, east: { x: 100, y: 10 }, far: { x: 300, y: 0 }, north: { x: 0, y: -50 }, loose: { x: 50, y: 0 } };
const links = [{ a: "m", b: "east" }, { a: "far", b: "m" }, { a: "m", b: "north" }, { a: "east", b: "far" }];
assert.equal(neighbour("m", "right", at, links), "east");
assert.equal(neighbour("m", "up", at, links), "north");
assert.equal(neighbour("m", "left", at, links), null);
assert.equal(neighbour("east", "left", at, links), "m");
assert.equal(neighbour("loose", "right", at, links), null);
assert.deepEqual(parseItems("?items=12,7,12,x,%3Cb%3E"), ["12", "7"]);
assert.deepEqual(parseItems(""), []);
let kept = {};
for (let n = 0; n < 22; n += 1) kept = rememberPositions(kept, `map${n}`, { a: { x: n, y: 0 } }, n);
assert.equal(Object.keys(kept).length, 20);
assert.ok(!("map0" in kept) && !("map1" in kept) && kept.map21.positions.a.x === 21);

// --- Actions relayed from the map window: only the three known shapes, cut to size
assert.deepEqual(parseGraphAction({ type: "show", itemId: "12", label: "Nakov (2020)", title: "T", extra: 1 }),
  { type: "show", itemId: "12", label: "Nakov (2020)", title: "T" });
assert.deepEqual(parseGraphAction({ type: "context", from: "Map · Nakov (2020)",
  entries: [{ itemId: "12", label: "L", page: 3, text: "T", extra: 1 }, { itemId: "13", label: "M" }, { itemId: "../x" }, null] }),
  { type: "context", from: "Map · Nakov (2020)", entries: [{ itemId: "12", label: "L", page: 3, text: "T" }, { itemId: "13", label: "M", page: null, text: "" }] });
assert.deepEqual(parseGraphAction({ type: "open", itemIds: ["1", 2, "x"] }), { type: "open", itemIds: ["1"] });
for (const bad of [null, "show", {}, { type: "show", itemId: 12 }, { type: "context", entries: [] }, { type: "quit" }]) {
  assert.equal(parseGraphAction(bad), null);
}
// sizes: text cut, counts capped, a page that is not a finite number is none, an id of 13 digits is not an id
const huge = "x".repeat(5000);
const cut = parseGraphAction({ type: "show", itemId: "1", label: huge, title: huge });
assert.deepEqual([cut.label.length, cut.title.length], [300, 500]);
const many = parseGraphAction({ type: "context", from: huge, entries: Array.from({ length: 80 }, (_, n) => ({ itemId: String(n), label: "", page: Infinity, text: huge })) });
assert.deepEqual([many.from.length, many.entries.length, many.entries[0].page, many.entries[0].text.length], [300, 60, null, 4000]);
assert.equal(parseGraphAction({ type: "show", itemId: "1234567890123", label: "", title: "" }), null);
assert.equal(parseGraphAction({ type: "open", itemIds: Array.from({ length: 300 }, (_, n) => String(n)) }).itemIds.length, 200);

// --- A layout is redone only when the papers, the lines or the arrangement change
assert.equal(layoutShape(["2", "1"], ["1|2"], "year"), layoutShape(["1", "2"], ["1|2"], "year"));
assert.notEqual(layoutShape(["1", "2"], ["1|2"], "year"), layoutShape(["1", "2"], ["1|2"], "author"));
assert.notEqual(layoutShape(["1", "2"], ["1|2"], "year"), layoutShape(["1", "2", "3"], ["1|2"], "year"));
assert.notEqual(layoutShape(["1", "2"], ["1|2"], "year"), layoutShape(["1", "2"], [], "year"));

// --- The left panel
assert.deepEqual(toggleKind(["cites", "similar"], "cites"), ["similar"]);
assert.deepEqual(toggleKind(["similar"], "similar"), ["similar"]); // the last one stays on
assert.deepEqual(toggleKind(["similar"], "cites"), ["cites", "similar"]); // in the order of the list
const lines = [{ a: "1", b: "2", reasons: [{ kind: "cites" }, { kind: "tag" }] }, { a: "2", b: "3", reasons: [{ kind: "cites" }] }];
assert.equal(countLinks(lines, [], "cites"), 2);
assert.equal(countLinks(lines, ["3"], "cites"), 1);
assert.equal(countLinks(lines, [], "similar"), 0);
const attr = (kind, name) => ({ kind, name });
const pp = [{ item_id: "1", attributes: [attr("tag", "bert")] }, { item_id: "2", attributes: [attr("tag", "bert"), attr("author", "Nakov, P.")] }];
assert.equal(countPapers(pp, [], attr("tag", "bert")), 2);
assert.equal(countPapers(pp, ["2"], attr("tag", "bert")), 1);
assert.equal(countPapers(pp, [], attr("tag", "gone")), 0);
assert.equal(parseYear("", [1997, 2021], "from"), null);
assert.equal(parseYear(" 2018 ", [1997, 2021], "from"), 2018);
assert.equal(parseYear("1800", [1997, 2021], "from"), null); // the span's first year is no limit
assert.equal(parseYear("2050", [1997, 2021], "to"), null);
assert.equal(parseYear("2050", [1997, 2021], "from"), 2021); // as a start it is a real limit
assert.equal(parseYear("1800", [1997, 2021], "to"), 1997);
assert.equal(parseYear("20x", [1997, 2021], "to"), undefined);
assert.equal(parseYear("1800", null, "from"), 1800);
const s1 = seenIn({ key: "", years: null, collections: [] }, "1,2", [{ year: 2019, attributes: [attr("collection", "B")] }, { year: null, attributes: [] }]);
assert.deepEqual([s1.years, s1.collections], [[2019, 2019], ["B"]]);
const s2 = seenIn(s1, "1,2", [{ year: 2010, attributes: [attr("collection", "A")] }]);
assert.deepEqual([s2.years, s2.collections], [[2010, 2019], ["A", "B"]]); // narrowing keeps the way back
assert.deepEqual(seenIn(s2, "9", [{ year: 2000, attributes: [] }]), { key: "9", years: [2000, 2000], collections: [] }); // another map starts afresh
assert.deepEqual(countLines(60, 90, 60, 0), ["Showing 60 of 90 connected papers. A map holds 60 at most."]);
assert.deepEqual(countLines(10, 10, 60, 3), ["3 hidden by the years or the collection."]);
assert.deepEqual(countLines(10, 10, 60, 0), []);
const shared1 = [{ kind: "tag", name: "bert", item_ids: ["1", "2"] }];
assert.equal(addState(shared1, []), "ok");
assert.equal(addState([], []), "none");
assert.equal(addState(shared1, addTag([], "tag", "bert")), "used");
const full8 = Array.from({ length: 8 }, (_, n) => ({ kind: "tag", name: `t${n}`, colour: n }));
assert.equal(addState(shared1, full8), "full");

// A typed request's answer keeps what the reader changed while it ran
const S = (o = {}) => ({ kinds: ["cites"], year_from: null, year_to: null, collection: null, ...o });
const sent = S();
assert.deepEqual(mergeReply(sent, S({ year_from: 2018 }), S({ year_to: 2020 })), S({ year_from: 2018, year_to: 2020 }));
assert.deepEqual(mergeReply(sent, S({ year_from: 2018 }), S({ year_from: 2010 })), S({ year_from: 2018 })); // both changed it: the answer wins
assert.deepEqual(mergeReply(sent, S({ kinds: ["cites", "tag"] }), S({ collection: "A" })), S({ kinds: ["cites", "tag"], collection: "A" }));
const now = S({ collection: "A" });
assert.equal(mergeReply(sent, S(), now), now); // nothing asked: the very same object, so nothing reloads
assert.equal(mergeReply(sent, S({ year_from: 2018 }), S({ year_from: 2018 })).year_from, 2018);


// --- Saved maps
assert.equal(defaultName("Map · Attention is all you need and 3 more"), "Attention is all you need and 3 more");
assert.equal(defaultName("Map"), "");
assert.equal(optionLine({ name: "Fact checking", missing: 0 }), "Fact checking");
assert.equal(optionLine({ name: "Fact checking", missing: 2 }), "Fact checking · 2 no longer indexed");
assert.equal(openable({ item_ids: [] }), false);
assert.equal(openable({ item_ids: ["1"] }), true);
assert.equal(missingLine(1), "1 paper on this map is no longer in the index.");
assert.equal(missingLine(3), "3 papers on this map are no longer in the index.");
assert.match(goneLine("Old"), /“Old”/);
assert.equal(leftOutLine(1), "1 paper no longer in the index was left out.");
assert.equal(leftOutLine(2), "2 papers no longer in the index were left out.");
// a seed that left the index is dropped; with none left, every paper starts the map
assert.deepEqual(startingPapers({ item_ids: ["1", "2"], seeds: ["2", "9"] }), ["2"]);
assert.deepEqual(startingPapers({ item_ids: ["1", "2"], seeds: ["9"] }), ["1", "2"]);
// positions of papers not on the map are not sent
const body = saveBody("N", ["1", "2"], ["1", "7"], defaultSettings(), [], "year", { "1": { x: 1, y: 2 }, "5": { x: 3, y: 4 } });
assert.deepEqual(body.positions, { "1": { x: 1, y: 2 } });
assert.deepEqual(body.seeds, ["1"]);
assert.equal(body.layout, "year");

assert.equal(edgeText([{ kind: "similar", aspect: "method" }, { kind: "similar" }, { kind: "tag", detail: "bert" }]), "similar: method · tag: bert");
assert.equal(edgeText([{ kind: "similar" }, { kind: "similar" }]), "similar passages");

console.log("graph window checks passed");
