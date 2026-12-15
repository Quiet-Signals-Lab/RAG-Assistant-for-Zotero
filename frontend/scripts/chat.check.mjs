// Assert-based checks for chat's markdown repair, its sources and the settings form. Run: npm test (in frontend/).
import assert from "node:assert/strict";
import { normaliseMarkdown as fix } from "../src/features/chat/markdown.ts";
import { answerNote, sourcesFromResponse, splitCitationMarks } from "../src/features/chat/sources.ts";
import { withEdits } from "../src/contexts/settingsEdits.ts";

// Ordinary inline bold is left alone.
const typical = "**Adversarial examples** are small changes [1].\n\n**Why it works**\n\n- Transfer [3].";
assert.equal(fix(typical), typical);
assert.equal(fix("A **key** point, and **another**."), "A **key** point, and **another**.");

// The broken shapes the repair exists for.
assert.equal(fix("**Title\n\n**\n\nBody"), "**Title**\n\nBody");
assert.equal(fix("Intro\n**\n\nTitle\n\n**"), "Intro\n\n**Title**");
assert.equal(fix("Intro text\n**Heading**\nBody"), "Intro text\n\n**Heading**\n\nBody");
assert.equal(fix("**Heading**Body runs on"), "**Heading**\n\nBody runs on");

// A bold label followed by a space stays on its line.
assert.equal(fix("**Note:** keep inline"), "**Note:** keep inline");

// The label says who wrote the answer; a message saved before the mark existed keeps the model's.
assert.equal(answerNote({ fromApp: true }), "from the app, not the model");
assert.equal(answerNote({}), "written by the model");
assert.equal(answerNote({ fromApp: false }), "written by the model");

// A source keeps the backend's number, which is the [N] in the answer, even when a turn's run 2, 5.
const sources = sourcesFromResponse({
  citations: [{ id: 2, title: "A" }, { id: 5, title: "B", authors: "Li", year: 2020 }],
  snippets: [{ citation_id: 5, snippet: "text", title: "B", page: 3 }, { citation_id: 2, snippet: "other", title: "A", page: null }],
});
assert.deepEqual(sources.map((s) => s.documentId), ["2", "5"]);
assert.equal(sources[1].snippets[0].text, "text");
assert.equal(sources[1].snippets[0].pageNumber, 3);
assert.equal(sources[0].snippets[0].pageNumber, undefined);
assert.equal(sources[0].author, "Unknown");

// A source keeps what Zotero needs to show it: the item key, and the group for a group library.
const linked = sourcesFromResponse({
  citations: [
    { id: 1, title: "A", item_id: "11", item_key: "AAAA1111", group_id: null },
    { id: 2, title: "B", item_id: "12", item_key: "BBBB2222", group_id: 555 },
    { id: 3, title: "C", item_key: "" },
  ],
  snippets: [],
});
assert.deepEqual(linked.map((s) => [s.itemId, s.itemKey, s.groupId]),
  [["11", "AAAA1111", undefined], ["12", "BBBB2222", 555], [undefined, undefined, undefined]]);

// A source keeps its item id, which is how its connected papers are found; chats saved before this have none.
const withIds = sourcesFromResponse({ citations: [{ id: 1, title: "A", item_id: "42" }, { id: 2, title: "B", item_id: "" }], snippets: [] });
assert.deepEqual(withIds.map((s) => s.itemId), ["42", undefined]);

// Each [N] in an answer is paired with the source of that number, which is what makes it a link.
const marks = (text, from) => splitCitationMarks(text, from).map((p) => (typeof p === "string" ? p : [p.mark, p.source?.itemKey ?? null]));
assert.deepEqual(marks("So [1][2] and [9]. See [p. 6].", linked),
  ["So ", ["[1]", "AAAA1111"], ["[2]", "BBBB2222"], " and ", ["[9]", null], ". See [p. 6]."]);
assert.deepEqual(marks("[2] opens it", linked), [["[2]", "BBBB2222"], " opens it"]);
// An answer saved before sources carried a key, or with no sources at all, keeps plain marks.
assert.deepEqual(marks("Old [2].", sources), ["Old ", ["[2]", null], "."]);
assert.deepEqual(marks("Old [2].", undefined), ["Old ", ["[2]", null], "."]);
assert.deepEqual(splitCitationMarks("No marks here."), ["No marks here."]);
assert.deepEqual(splitCitationMarks(""), []);

// Unsaved edits sit over the saved settings, whatever those become.
const saved = {
  theme: "light", zoteroPath: "/z", activeProviderId: "ollama",
  providers: { openai: { enabled: true, credentials: { api_key: "•••abc", base_url: "u" } } },
};
const edits = { zoteroPath: "/typed", providers: { openai: { credentials: { base_url: "v" } }, groq: { enabled: true } } };
const form = withEdits({ ...saved, theme: "dark" }, edits);
assert.equal(form.theme, "dark");
assert.equal(form.zoteroPath, "/typed");
assert.deepEqual(form.providers.openai, { enabled: true, credentials: { api_key: "•••abc", base_url: "v" } });
assert.deepEqual(form.providers.groq, { enabled: true, credentials: {} });
assert.equal(JSON.stringify(withEdits(saved, {})), JSON.stringify(saved)); // clean form, Save stays off
assert.equal(JSON.stringify(withEdits(saved, { zoteroPath: "/z" })), JSON.stringify(saved)); // typed back to the saved value

// Credentials need the active provider in the POST for the backend to reload them; nothing else does.

console.log("chat checks passed");
