// Assert-based checks for the Connections list's pure helpers. Run: npm test (in frontend/).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  alsoIn, citationsPending, CLOSED_BY_DEFAULT, connectedIds, contextEntries, contextLine, emptyLine, groupLabel, loadedLine, mapOpenLine, noCitesLine, notConnected,
  onlineLine, paperLabel, rowLine, sharedWords, stepLine, unfinishedLine, withinIds,
} from "../src/features/graph/logic.ts";

const paper = (item_id, authors, year, extra = {}) =>
  ({ item_id, item_key: `KEY${item_id}`, group_id: null, title: `Paper ${item_id}`, year, authors, ...extra });
const passage = (id, text, page = null) => ({ id, text, page, section: "Method" });
const reason = (kind, extra = {}) => ({ kind, direction: null, detail: "", score: 0, a: null, b: null, ...extra });

const self = paper("2", ["Lee, A."], 2020);
const lstm = paper("1", ["Hochreiter, S.", "Schmidhuber, J."], 1997);
const third = paper("3", ["Da San Martino, G.", "Yu, S.", "Nakov, P."], 2021);
const connections = {
  item: self,
  groups: [
    { kind: "cites", rows: [{ paper: lstm, reasons: [reason("cites", { direction: "out", detail: "[11] Hochreiter.", a: passage("2:0", "LSTMs [11] remain strong.", 3) })] }] },
    { kind: "similar", rows: [{ paper: third, reasons: [reason("similar", { score: 0.91, a: passage("2:1", "We fine-tune.", 5), b: passage("3:0", "We also fine-tune.", 2) })] }] },
    { kind: "tag", rows: [
      { paper: lstm, reasons: [reason("tag", { detail: "bert" }), reason("tag", { detail: "nlp" })] },
      { paper: third, reasons: [reason("tag", { detail: "bert" })] },
    ] },
  ],
};

// Group names; the groups that come from Zotero fields start closed. An unknown kind still gets a name.
assert.deepEqual(["cites", "similar", "tag", "collection", "related", "author", "method"].map(groupLabel),
  ["Cites, or is cited by", "Similar passages", "Same tag", "Same collection", "Related in Zotero", "Same author", "Same method"]);
assert.deepEqual([...CLOSED_BY_DEFAULT].sort(), ["author", "collection", "related", "tag"]);

// A paper's short name
assert.equal(paperLabel(third), "Da San Martino et al. (2021)");
assert.equal(paperLabel(lstm), "Hochreiter & Schmidhuber (1997)");
assert.equal(paperLabel(paper("9", ["UNESCO"], null)), "UNESCO (n.d.)");
assert.equal(paperLabel(paper("9", [], 1997, { title: "Long Short-Term Memory" })), "Long Short-Term Memory (1997)");

// The line under a paper's name: the reason in this group, then the other groups it is in
assert.deepEqual(alsoIn(connections, "1", "cites"), ["tag"]);
assert.deepEqual(alsoIn(connections, "3", "tag"), ["similar"]);
assert.equal(rowLine("cites", [reason("cites", { direction: "out" })], ["tag"]), "this paper cites it · also a tag");
assert.equal(rowLine("cites", [reason("cites", { direction: "in" })], []), "it cites this paper");
assert.equal(rowLine("cites", [reason("cites", { direction: "in" }), reason("cites", { direction: "out" })], []), "they cite each other");
assert.equal(rowLine("similar", [reason("similar"), reason("similar")], []), "2 similar passages");
assert.equal(rowLine("similar", [reason("similar")], ["cites"]), "1 similar passage · also a citation");
assert.equal(rowLine("tag", connections.groups[2].rows[0].reasons, ["similar", "author"]), "tag: bert, nlp · also similar passages, an author");
assert.equal(rowLine("related", [reason("related")], []), "related in Zotero");
// Shared works: three titles at most, then how many more, and the tail after it.
const works = (n) => Array.from({ length: n }, (_, i) => reason("works", { detail: "ABCDEF"[i] }));
assert.equal(rowLine("works", works(3), []), "cite the same works: A; B; C");
assert.equal(rowLine("works", works(6), ["cites", "similar"]), "cite the same works: A; B; C and 3 more · also a citation, similar passages");
assert.equal(rowLine("works", works(4), []), "cite the same works: A; B; C and 1 more");
assert.equal(rowLine("method", [reason("method", { detail: "BERT fine-tuning" })], ["collection"]), "method: BERT fine-tuning · also a collection");

// Every connected paper once, in the order first listed
assert.deepEqual(connectedIds(connections), ["1", "3"]);
assert.deepEqual(connectedIds({ item: self, groups: [] }), []);

// Matching words: four letters or more, not a common word, found in both; a hyphen or space joins neighbours
const a = "Most teams built on pre-trained transformers, fine-tuned on the task data.";
const b = "Our system is a RoBERTa model fine-tuned with a CRF layer; this Task was hard.";
const [inA, inB] = sharedWords(a, b);
assert.deepEqual(inA.map(([s, e]) => a.slice(s, e)), ["fine-tuned", "task"]);
assert.deepEqual(inB.map(([s, e]) => b.slice(s, e)), ["fine-tuned", "Task"]);
assert.deepEqual(sharedWords("With these models", "with those models there"), [[[11, 17]], [[11, 17]]]);
assert.deepEqual(sharedWords("", "anything here"), [[], []]);

// Progress: a step that cannot finish says what is left and never claims to be working
assert.deepEqual(stepLine({ done: 986, total: 986 }, false), { state: "done", text: "done", percent: 100 });
assert.deepEqual(stepLine({ done: 412, total: 2300 }, true), { state: "working", text: "412 of 2,300", percent: 17 });
assert.deepEqual(stepLine({ done: 985, total: 986 }, false), { state: "waiting", text: "985 of 986 · 1 left", percent: 99 });
assert.deepEqual(stepLine({ done: 0, total: 0 }, true), { state: "waiting", text: "not started", percent: 0 });
assert.equal(onlineLine({ done: 3, total: 1200 }), "Looked up 3 of 1,200 papers that have a DOI.");
assert.equal(onlineLine({ done: 0, total: 0 }), "No paper has a DOI to look up yet.");
assert.equal(onlineLine(undefined), "No paper has a DOI to look up yet.");
assert.deepEqual(stepLine(undefined, false), { state: "waiting", text: "not started", percent: 0 });

// An empty list says why it is empty
const status = (done, running) => ({ running, error: null, steps: { citations: { done, total: 986 }, similar: { done, total: 986 } } });
const UNBUILT = "Connections have not been worked out for every paper yet. Start them in Library, under Connections.";
assert.equal(emptyLine(status(412, true), false), "Connections are still being worked out (412 of 986 papers). This list fills in as they finish.");
assert.equal(emptyLine({ running: true, error: null, steps: {} }, false), "Connections are still being worked out. This list fills in as they finish.");
assert.equal(emptyLine(status(412, false), true), UNBUILT);
assert.equal(emptyLine({ running: false, error: null, steps: {} }, false), UNBUILT);
assert.equal(emptyLine(status(986, false), false), "No connected papers found for this one.");
assert.equal(emptyLine(status(986, false), true), "");
assert.equal(emptyLine(null, false), "No connected papers found for this one.");
assert.equal(emptyLine(null, true), "");
// Citations unfinished while similar is done: not "none found"
const half = (c, s, running) => ({ running, error: null, steps: { citations: { done: c, total: 986 }, similar: { done: s, total: 986 } } });
assert.equal(emptyLine(half(100, 986, true), false), "Connections are still being worked out (100 of 986 papers). This list fills in as they finish.");

// With rows, the same line says the list may be missing something; it is empty only when both steps are done
assert.equal(unfinishedLine(half(412, 300, true)), "Connections are still being worked out (300 of 986 papers). This list fills in as they finish.");
assert.equal(unfinishedLine(half(986, 986, true)), "");
assert.equal(unfinishedLine(half(0, 0, false)), UNBUILT);
assert.equal(unfinishedLine(null), "");
assert.equal(noCitesLine(undefined), "");
assert.equal(noCitesLine(half(412, 986, true)), "Not worked out yet.");
assert.equal(noCitesLine(half(986, 986, false)), "None found in your library yet.");
assert.equal(noCitesLine(null), "None found in your library yet.");
assert.equal(citationsPending(half(986, 0, true)), false);
assert.equal(citationsPending(half(985, 986, true)), true);
// A missing PDF keeps citations short for good: once the build has stopped, only similar counts
assert.equal(unfinishedLine(half(985, 986, false)), "");
assert.equal(emptyLine(half(985, 986, false), false), "No connected papers found for this one.");
assert.equal(noCitesLine(half(985, 986, false)), "None found in your library yet.");
assert.equal(citationsPending(half(985, 986, false)), false);
assert.equal(unfinishedLine(half(986, 985, false)), UNBUILT);
assert.equal(citationsPending({ running: false, error: null, steps: {} }), true);

// "Not connected" names both papers, and cannot be made without both keys
assert.deepEqual(notConnected(self, lstm, "similar"),
  { kind: "not_connected", a_key: "KEY2", b_key: "KEY1", link: "similar", a_label: "Lee (2020)", b_label: "Hochreiter & Schmidhuber (1997)" });
assert.equal(notConnected({ ...self, item_key: "" }, lstm, "similar"), null);
assert.equal(notConnected(self, { ...lstm, item_key: "" }, "similar"), null);

// Context: one entry per connected paper, with that paper's own passage when a reason has one
assert.deepEqual(contextEntries(connections), [
  { itemId: "1", label: "Hochreiter & Schmidhuber (1997)", page: null, text: "" },
  { itemId: "3", label: "Da San Martino et al. (2021)", page: 2, text: "We also fine-tune." },
]);
assert.deepEqual(contextEntries(connections, "3"), [{ itemId: "3", label: "Da San Martino et al. (2021)", page: 2, text: "We also fine-tune." }]);

// Search within: an empty set is no limit at all, so it is never sent as one
assert.deepEqual(withinIds({ itemIds: ["1", "3"] }), ["1", "3"]);
assert.equal(withinIds({ itemIds: [] }), undefined);

// Only the papers actually added are counted, and a repeat says so
assert.equal(contextLine(3, 3), "Added 3 connected papers to the RAG Chat context.");
assert.equal(contextLine(1, 1), "Added 1 connected paper to the RAG Chat context.");
assert.equal(contextLine(2, 5), "Added 2 connected papers to the RAG Chat context. 3 were already there.");
assert.equal(contextLine(4, 5), "Added 4 connected papers to the RAG Chat context. 1 was already there.");
assert.equal(contextLine(0, 5), "All 5 connected papers were already in the RAG Chat context.");
assert.equal(contextLine(0, 1), "That paper was already in the RAG Chat context.");
assert.equal(loadedLine(1), "1 connected paper.");
assert.equal(loadedLine(12), "12 connected papers.");
assert.equal(withinIds(null), undefined);

// The client names every route the backend serves
const client = readFileSync(new URL("../src/api/graph.ts", import.meta.url), "utf8");
for (const route of ["/api/graph/item/", "/api/graph/link?", "/api/graph/map", "/api/graph/status", "/api/graph/build",
  "/api/graph/pause", "/api/graph/corrections", "/api/graph/pdf/"]) assert.ok(client.includes(route), route);

// A failed request keeps the backend's message and carries its HTTP status
import { errorFromResponse, statusOf } from "../src/api/errors.ts";
const notReady = await errorFromResponse(new Response(JSON.stringify({ detail: "This paper's connections are not ready yet." }), { status: 404 }));
assert.equal(notReady.message, "This paper's connections are not ready yet.");
assert.equal(statusOf(notReady), 404);
assert.equal(statusOf(await errorFromResponse(new Response("boom", { status: 500 }))), 500);
assert.equal((await errorFromResponse(new Response("boom", { status: 500 }))).message, "Request failed: 500 boom");
assert.equal(statusOf(new Error("The app's background service is not responding.")), undefined);

assert.equal(rowLine("similar", [reason("similar", { aspect: "method" }), reason("similar")], ["cites"]),
  "2 similar passages · about the method · also a citation");

console.log("graph checks passed");

// A list over the map's limit says how many will be shown; one that fits says nothing.
assert.equal(mapOpenLine(60), "");
assert.equal(mapOpenLine(61), "A map holds 60 papers: opening the first 60 of 61.");
