// Assert-based checks for the Connections model steps and Compare. Run: npm test (in frontend/).
import assert from "node:assert/strict";
import { aboutLine, cloudHint, COLUMNS, etaText, modelLine, modelRow, NO_MODEL, similarEdgeText } from "../src/features/graph/aspects.ts";
import { shownColumns, toggledColumns, thingColumns } from "../src/features/graph/things.ts";
import { notConnected } from "../src/features/graph/logic.ts";
import { compareCsv, compareMarkdown } from "../src/features/graph/compareExport.ts";

const sim = (aspect) => ({ kind: "similar", aspect });
assert.equal(aboutLine([sim("method"), sim(null), sim("method")]), "about the method");
assert.equal(aboutLine([sim("data"), sim("finding")]), "about the data or source and the finding");
assert.equal(aboutLine([{ kind: "similar" }, { kind: "tag", aspect: "method" }]), "");
assert.equal(similarEdgeText([{ kind: "similar" }]), "similar passages");
assert.equal(similarEdgeText([sim("method"), { kind: "similar" }]), "similar: method");
assert.equal(similarEdgeText([sim("problem"), sim("finding")]), "similar: problem, finding");

assert.deepEqual([null, 30, 59, 60, 2400, 3599, 3600, 5400].map(etaText),
  ["", "under a minute left", "under a minute left", "about 1 min left", "about 40 min left", "about 60 min left", "about 1 h left", "about 2 h left"]);
assert.equal(modelLine("ollama/qwen3:4b-instruct", true, false, 2400),
  "qwen3:4b-instruct on this computer · not measured for this step · about 40 min left");
assert.equal(modelLine("openai/gpt-4.1-mini", false, true, null), "gpt-4.1-mini");
assert.equal(cloudHint("OpenAI", 2300),
  "Off: these steps use only a model on this computer. On: up to 2,300 passages from your library are sent to OpenAI.");
assert.equal(cloudHint("OpenAI", null),
  "Off: these steps use only a model on this computer. On: passages from your library are sent to OpenAI.");

// Start shows whenever the step is not running, so a stopped started step can be restarted
assert.deepEqual(modelRow(false, true, false, ""), { start: true, meta: "model" });
assert.deepEqual(modelRow(true, true, false, ""), { start: false, meta: "model" });
assert.deepEqual(modelRow(true, false, false, ""), { start: true, meta: "model" });
assert.equal(modelRow(false, false, true, "").start, false);
// the model line follows Connections' own rule; nothing until the status says
assert.equal(modelRow(false, false, false, undefined).meta, "none");
assert.equal(modelRow(false, false, false, NO_MODEL).meta, "choose");
assert.equal(modelRow(false, false, false, "Your language model is a cloud service.").meta, "problem");

const paper = (item_id, authors, year, title) => ({ item_id, item_key: `KEY${item_id}`, group_id: null, title, year, authors });
const table = {
  title: "3 pinned papers", date: "30 November 2026", columns: COLUMNS.slice(0, 2), rows: [
    { paper: paper("1", ["Da San Martino, G.", "Yu, S."], 2019, "Fine-grained analysis"),
      cells: { problem: { passage: { id: "1:0", text: "We detect the  fragments | that\ncontain propaganda.", page: 1, section: "Introduction" }, source: "model" },
               method: { passage: null, source: "model" } } },
    { paper: paper("2", [], null, "Untitled draft"),
      cells: { problem: null, method: { passage: { id: "2:3", text: '=He said "no", twice.', page: null, section: "" }, source: "fallback" } } },
  ],
};
assert.equal(compareMarkdown(table), [
  "# Compare: 3 pinned papers", "", "From my Zotero library, 30 November 2026.", "",
  "| Paper | Problem | Method |", "| --- | --- | --- |",
  "| Da San Martino & Yu (2019). Fine-grained analysis | “We detect the fragments \\| that contain propaganda.” (p. 1) | No passage found |",
  "| Untitled draft (n.d.) | Not worked out yet | “=He said \"no\", twice.” |", "",
].join("\n"));
assert.equal(compareCsv(table), "\ufeff" + [
  "Paper,Year,Zotero key,Problem,Problem page,Method,Method page",
  "Da San Martino & Yu (2019). Fine-grained analysis,2019,KEY1,We detect the fragments | that contain propaganda.,1,No passage found,",
  `Untitled draft (n.d.),,KEY2,Not worked out yet,,"'=He said ""no"", twice.",`,
].join("\r\n") + "\r\n");

// thing columns follow the Look for setting and never share an id with an aspect column
assert.deepEqual(thingColumns().map((c) => c.label), ["Shared methods", "Shared problems", "Shared datasets", "Shared measures", "Shared software"]);
assert.deepEqual(thingColumns().map((c) => c.id), ["thing:method", "thing:problem", "thing:dataset", "thing:measure", "thing:software"]);
assert.equal(thingColumns({ sources: true }).at(-1).label, "Shared periods");
assert.deepEqual(thingColumns({ methods: false, data: false }), []);
// a picked thing column whose group is turned off falls back to the aspects, never to nothing
assert.deepEqual(shownColumns(["thing:method"], { methods: false }), COLUMNS);
assert.deepEqual(shownColumns(["thing:method", "method"], { methods: false }).map((c) => c.id), ["method"]);
assert.deepEqual(shownColumns(["thing:method", "method"]).map((c) => c.id), ["method", "thing:method"]);
// a click works on what the menu shows: after the fallback, unticking "problem" leaves the other three aspects
assert.deepEqual(toggledColumns(["thing:method"], "problem", { methods: false }), ["data", "method", "finding"].sort((a, b) => COLUMNS.findIndex((c) => c.id === a) - COLUMNS.findIndex((c) => c.id === b)));
assert.deepEqual(toggledColumns(["method"], "finding"), ["method", "finding"]);
assert.deepEqual(toggledColumns(["method"], "thing:method"), ["method", "thing:method"]);
assert.deepEqual(toggledColumns(["method"], "method"), ["method"]);
// a thing cell exports its passage and then its thing names joined by "; "
const things = { ...table, columns: [{ id: "thing:method", label: "Methods" }], rows: [{ paper: paper("4", [], 2002, "T"), cells: { "thing:method": { passage: { id: "4:1", text: "We use BERT | LSTM.", page: 2, section: "" }, things: [{ id: "a", name: "BERT" }, { id: "b", name: "A|B" }], source: "things" } } }] };
assert.equal(compareMarkdown(things).split("\n")[6], "| T (2002) | “We use BERT \\| LSTM.” (p. 2) — BERT; A\\|B |");
assert.ok(compareCsv(things).includes("We use BERT | LSTM. — BERT; A|B,2"));
// names without a passage are still written, as the table shows them
const bare = { ...things, rows: [{ ...things.rows[0], cells: { "thing:method": { passage: null, things: [{ id: "a", name: "BERT" }], source: "things" } } }] };
assert.equal(compareMarkdown(bare).split("\n")[6], "| T (2002) | No passage found — BERT |");
assert.ok(compareCsv(bare).includes("No passage found — BERT,"));
// "Not connected" for a shared thing names both wordings; with one or none it stays the plain pair
const [pa, pb] = [paper("1", [], 2000, "A"), paper("2", [], 2001, "B")];
assert.deepEqual(notConnected(pa, pb, "method", { a_wording: "BERT", b_wording: "bert-base" }), { kind: "not_connected", a_key: "KEY1", b_key: "KEY2", link: "method", a_label: "A (2000)", b_label: "B (2001)", a_wording: "BERT", b_wording: "bert-base" });
assert.equal("a_wording" in notConnected(pa, pb, "method", { a_wording: "BERT" }), false);

// a title with a pipe, a line break or a leading tab cannot break the Markdown row or run as a formula
const rough = { ...table, columns: COLUMNS.slice(0, 1), rows: [{ paper: paper("3", [], 2001, "\tA | B\nC"), cells: { problem: null } }] };
assert.equal(compareMarkdown(rough).split("\n")[6], "| A \\| B C (2001) | Not worked out yet |");
assert.ok(compareCsv(rough).includes(`"'\tA | B\nC (2001)"`));

// formula starters are neutralised; commas, quotes and line breaks are quoted
const odd = (text) => compareCsv({ ...table, columns: COLUMNS.slice(0, 1), rows: [{ paper: paper("1", [], 2000, "T"), cells: { problem: { passage: { id: "1:0", text, page: null, section: "" }, source: "model" } } }] }).split("\r\n")[1];
for (const c of ["=", "+", "-", "@"]) assert.ok(odd(`${c}1 x`).includes(`,'${c}1 x,`), c);
assert.ok(odd("a, b").includes(',"a, b",'));

console.log("graph model checks passed");
