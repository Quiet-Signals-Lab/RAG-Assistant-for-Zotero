// Assert-based checks for shared things' pure helpers. Run: npm test (in frontend/).
import assert from "node:assert/strict";
import {
  chipLabel, correctionLine, idOf, kindLabel, LOOK_FOR, lookFor, mergeBody, nextId, notThisBody, notThisLabel,
  refFromId, renameBody, reviewQuestion, roleLabel, splitOffBody, THING_KINDS, wordingCount,
} from "../src/features/graph/things.ts";
import { groupLabel, stopLabel } from "../src/features/graph/logic.ts";
import { edgeText, LINK_KINDS } from "../src/features/graph/window/edgeText.ts";
import { choices } from "../src/features/graph/window/colourTags.ts";

const ref = (item_key, wording, kind = "method") => ({ item_key, kind, wording });
const row = (id, key, wording, surface, role, authors, year) => ({
  paper: { item_id: id, item_key: key, group_id: null, title: `Paper ${id}`, year, authors }, role, surface,
  mention: ref(key, wording), passage: { id: `${id}:0`, text: surface, page: 3, section: "", mark: [0, surface.length] },
});
const page = {
  id: "method:K1:bert fine tuned", kind: "method", name: "BERT, fine-tuned",
  wordings: [{ wording: "roberta model fine tuned", surface: "RoBERTa model fine-tuned", papers: 1, count: 1, refs: [ref("K2", "roberta model fine tuned")] }],
  named_count: 1, named_refs: [ref("K1", "bert fine tuned")],
  broader: [], narrower: [], others: [{ id: "method:K3:crf layer", name: "CRF layer", papers: 2 }],
  papers: [row("1", "K1", "bert fine tuned", "BERT, fine-tuned", "compares", ["Lee, A."], 2019),
           row("2", "K2", "roberta model fine tuned", "RoBERTa model fine-tuned", "uses", ["Jurkiewicz, D."], 2020)],
};

// Kinds and their words; people, places and periods are the same name, never the same person
assert.deepEqual(THING_KINDS, ["method", "problem", "dataset", "measure", "software", "source", "person", "place", "period"]);
assert.deepEqual(["method", "dataset", "person"].map(kindLabel), ["Method", "Dataset", "Person"]);
assert.equal(chipLabel({ id: "x", kind: "method", name: "BERT fine-tuning", papers: 9 }), "Method: BERT fine-tuning, in 9 papers");
assert.deepEqual(["uses", "compares", "mentions"].map(roleLabel), ["uses it", "compares against it", "mentions it"]);
assert.equal(reviewQuestion("method"), "Do these two passages name the same method?");
assert.equal(reviewQuestion("software"), "Do these two passages name the same software?");
assert.equal(reviewQuestion("person"), "Do these two passages give the same name?");
assert.equal(notThisLabel("dataset"), "Not this dataset");
assert.equal(notThisLabel("person"), "Not this name");
assert.deepEqual(["method", "person", "place", "period", "software"].map(groupLabel),
  ["Same method", "Same name (person)", "Same name (place)", "Same name (period)", "Same software"]);

// "Look for"
assert.deepEqual(LOOK_FOR.map((g) => [g.key, g.label, g.on]), [
  ["methods", "Methods and problems", true], ["data", "Datasets, measures, software", true],
  ["sources", "Sources, archives, people, places, periods", false]]);
assert.deepEqual(lookFor(undefined), { methods: true, data: true, sources: false });
assert.deepEqual(lookFor({ sources: true }), { methods: true, data: true, sources: true });

// A thing's id names one of its mentions
assert.equal(idOf(ref("K2", "roberta model fine tuned")), "method:K2:roberta model fine tuned");
assert.deepEqual(refFromId("method:K2:roberta model fine tuned"), ref("K2", "roberta model fine tuned"));
assert.deepEqual(refFromId("method:K2:a: b"), ref("K2", "a: b"));
assert.equal(refFromId("nonsense"), null);
assert.equal(refFromId("colour:K2:red"), null);
assert.equal(refFromId("method:K2:"), null);

// Corrections made on a thing's page
assert.deepEqual(mergeBody(page, page.others[0]),
  { kind: "same", a: [ref("K1", "bert fine tuned")], b: [ref("K3", "crf layer")], a_label: "BERT, fine-tuned", b_label: "CRF layer" });
assert.equal(mergeBody(page, { id: "nonsense", name: "x" }), null);
assert.equal(mergeBody({ ...page, papers: [] }, page.others[0]), null);
assert.deepEqual(splitOffBody(page, "roberta model fine tuned"),
  { kind: "different", a: [ref("K2", "roberta model fine tuned")], b: [ref("K1", "bert fine tuned")],
    a_label: "RoBERTa model fine-tuned", b_label: "BERT, fine-tuned" });
// every mention moves, not one per paper; an empty or oversized side sends nothing
assert.equal(wordingCount(page), 2); // the named wording plus one variant
assert.equal(wordingCount({ ...page, named_count: 0, named_refs: [] }), 1); // renamed: the variants alone
const many = { ...page, wordings: [{ ...page.wordings[0], count: 2, refs: [ref("K2", "roberta model fine tuned"), ref("K4", "roberta model fine tuned")] }] };
assert.deepEqual(splitOffBody(many, "roberta model fine tuned").a.map((r) => r.item_key), ["K2", "K4"]);
assert.equal(splitOffBody(page, "unknown wording"), null);
assert.equal(splitOffBody({ ...page, named_count: 0, named_refs: [] }, "roberta model fine tuned"), null);
// a cut list (count above its refs) is never sent, on either side
assert.equal(splitOffBody({ ...page, wordings: [{ ...page.wordings[0], count: 600 }] }, "roberta model fine tuned"), null);
assert.equal(splitOffBody({ ...page, named_count: 600 }, "roberta model fine tuned"), null);
assert.deepEqual(notThisBody(page, page.papers[1]),
  { kind: "not_this", mention: ref("K2", "roberta model fine tuned"), label: "RoBERTa model fine-tuned in Jurkiewicz (2020)" });
assert.deepEqual(renameBody(page, "  BERT fine-tuning "),
  { kind: "rename", mention: ref("K1", "bert fine tuned"), name: "BERT fine-tuning", label: "BERT, fine-tuned" });
assert.equal(renameBody(page, "   "), null);
assert.equal(renameBody(page, "BERT, fine-tuned"), null);
assert.equal(renameBody(page, "x".repeat(121)), null);
assert.equal(renameBody({ ...page, papers: [] }, "New name"), null);

// After a correction the page follows a mention that stays in the thing
assert.equal(nextId(page, [ref("K1", "bert fine tuned")]), "method:K2:roberta model fine tuned");
assert.equal(nextId(page, [ref("K2", "roberta model fine tuned")]), page.id);
assert.equal(nextId(page, page.papers.map((r) => r.mention)), null);

// "Your corrections"
const c = (body) => ({ id: "1", at: "2026-11-30T10:00:00Z", ...body });
assert.equal(correctionLine(c({ kind: "same", a: [ref("K1", "a")], b: [ref("K2", "b")], a_label: "fine-tuned BERT", b_label: "BERT fine-tuning" })),
  "Same method: “fine-tuned BERT” and “BERT fine-tuning”");
assert.equal(correctionLine(c({ kind: "different", a: [ref("K1", "transformer", "method")], b: [ref("K2", "transformer")] })),
  "Not the same method: “transformer” and “transformer”");
assert.equal(correctionLine(c({ kind: "same", a: [ref("K1", "foucault", "person")], b: [ref("K2", "m foucault", "person")], a_label: "Foucault", b_label: "M. Foucault" })),
  "Same name (person): “Foucault” and “M. Foucault”");
assert.equal(correctionLine(c({ kind: "different", a: [ref("K1", "paris", "place")], b: [ref("K2", "paris", "place")] })),
  "Not the same name (place): “paris” and “paris”");
assert.equal(correctionLine(c({ kind: "kind_of", a: [ref("K1", "roberta")], b: [ref("K2", "bert")], a_label: "RoBERTa", b_label: "BERT" })),
  "“RoBERTa” is a kind of “BERT”");
assert.equal(correctionLine(c({ kind: "not_this", mention: ref("K2", "x", "dataset"), label: "PTC in Lee (2020)" })), "Not this dataset: PTC in Lee (2020)");
assert.equal(correctionLine(c({ kind: "not_this", mention: ref("K2", "x", "person"), label: "Smith in Lee (2020)" })), "Not this name: Smith in Lee (2020)");
assert.equal(correctionLine(c({ kind: "rename", mention: ref("K1", "x"), name: "BERT fine-tuning", label: "BERT, fine-tuned" })),
  "Renamed “BERT, fine-tuned” to “BERT fine-tuning”");

// The map's text on a line, and colour tags made from things
const thingLinks = LINK_KINDS.filter((k) => THING_KINDS.includes(k.kind));
assert.equal(thingLinks.length, 9);
assert.ok(thingLinks.every((k) => k.on === false));
assert.equal(edgeText([{ kind: "method", detail: "BERT fine-tuning" }]), "method: BERT fine-tuning");
assert.equal(edgeText([{ kind: "person", detail: "Michel Foucault" }]), "person: Michel Foucault");
assert.deepEqual(choices([{ kind: "method", name: "BERT fine-tuning", item_ids: ["a", "b"] },
  { kind: "person", name: "Michel Foucault", item_ids: ["a", "b"] }], []).map((g) => g.label), ["Methods", "People"]);

// The grouping row's stop button: plain wording, and "Stopping…" until the regroup has ended
assert.equal(stopLabel(false), "Stop grouping");
assert.equal(stopLabel(true), "Stopping…");
console.log("graph things checks passed");
