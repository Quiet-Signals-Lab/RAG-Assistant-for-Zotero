"""Measure whether chat answers are backed by the passages they cite: freeze answers, label them by hand, score checkers.

Three steps, in order (plan: research_notes/Quality bottlenecks/answer_evaluation.md, Q6 steps 1 and 2).

  dump      Run chosen questions through the real chat pipeline, with the real model, in-process, and
            write the questions, readings, answers, numbered sources and the passages sent with each.
            Takes 20-30 minutes and needs the model server. Saves after every turn and resumes if run
            again with the same --out. The chosen questions are every real message in sessions.json
            (each session replayed as its own conversation) and whole conversations from the labelled
            turns until about 40 covered and 13 uncovered turns are in (seeded, so the same every time).
  sheet     Turn a dump into one HTML file to open in a browser: no server, no network, nothing from
            any checker. For each answer sentence that carries a source number you mark whether the
            cited passage backs it up and whether the citation is right; for each answer, whether it
            answers what you asked. "Save labels to file" downloads the labels as JSON.
  checkers  Score each labelled sentence with the checkers (the app's entailment model, MiniCheck
            Flan-T5-Large, MiniCheck RoBERTa-Large), tune each threshold on half the answers and report
            sensitivity, specificity, balanced accuracy and kappa on the other half.

    python scripts/eval_answers.py dump                  # writes eval/answers-<date>.json in the profile folder
    python scripts/eval_answers.py dump --provider lmstudio --model qwen/qwen3-8b --out answers.json
    python scripts/eval_answers.py sheet --dump ~/.zotero-llm/profiles/default/eval/answers-2026-12-15.json
    python scripts/eval_answers.py checkers --dump answers.json --labels labels.json --hf-home ~/.cache/huggingface

The dump and labels hold passages from the library: keep them out of the repository.
The model comes from the profile's settings (active provider and model, with its address or key)
unless --provider or --model say otherwise. Keys are never printed.
"""

import argparse
import hashlib
import json
import random
import re
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval_chat import CITE  # noqa: E402
from eval_retrieval import PROFILE, build_bot  # noqa: E402

FAILED = re.compile(r"^(Model Response Failed|.{1,30} Rate Limit Exceeded|.{1,30} Authentication Failed|Context Too Long)")
ABBREVIATIONS = {"al", "e.g", "i.e", "fig", "figs", "vs", "cf", "dr", "etc", "eq", "no", "approx", "ca", "resp"}
SUPPORT, CITATION, ANSWER = ("full", "partial", "none"), ("right", "wrong_other", "wrong_none"), ("yes", "partly", "no")


# ---- sentences and selection ---------------------------------------------------

def split_sentences(text: str) -> list:
    """The answer's sentences in order, one per line of a list too. A citation written after its
    full stop ("claim. [1]", "claim. [1] Next sentence") goes back to its sentence, and "et al." or
    "e.g." does not end one."""
    pieces, start = [], 0
    for m in re.finditer(r"(?<=[.!?])\s+|\n+", text):
        word = re.findall(r"[\w.]+$", text[start:m.start()])
        initial = word and re.fullmatch(r"[A-Z]\.", word[0])
        if "\n" not in m.group() and (text[m.end():m.end() + 1].islower() or initial or (word and word[0].lower().rstrip(".") in ABBREVIATIONS)):
            continue
        pieces.append(text[start:m.start()].strip())
        start = m.end()
    pieces.append(text[start:].strip())
    out = []
    for p in pieces:
        # Before a capital the number closes the sentence before it: all 40 such sentences in the answers of
        # 2026-12-15 did, and each was scored as citing the wrong source. "[1] argues that" keeps its number.
        lead = re.match(r"(?:\[\d+\]\s*)+(?=[A-Z])", p) if out else None
        if lead:
            out[-1] += " " + lead.group().strip()
            p = p[lead.end():]
        if out and re.fullmatch(r"(\[\d+\]\s*)+[.!?]?", p):
            out[-1] += " " + p
        elif p:
            out.append(p)
    return out


def sentence_rows(answer: str, passage_numbers) -> list:
    """Each sentence: index, text, the source numbers it cites, and whether a passage for one of them
    was sent with this question (only those can be labelled)."""
    rows = []
    for i, text in enumerate(split_sentences(answer)):
        cites = list(dict.fromkeys(int(n) for n in CITE.findall(text)))
        rows.append({"i": i, "text": text, "cites": cites, "labelable": bool(set(cites) & set(passage_numbers))})
    return rows


def claim_text(sentence: str) -> str:
    """The sentence as a checker should read it: without citations, list markers or markdown emphasis."""
    text = re.sub(r"^\s*(#+\s*|[-*•]\s+|\d+[.)]\s+)", "", CITE.sub("", sentence))
    return re.sub(r"\s+([.,;:])", r"\1", " ".join(text.replace("*", "").replace("`", "").split()))


def select(sessions: dict, labelled: dict, seed: int, covered: int = 40, uncovered: int = 13, slack: int = 3) -> list:
    """The conversations to replay: every real session, then whole labelled conversations, in random
    order from the seed (those holding uncovered turns first, as they are rare), each taken if it helps a count still short without taking either over by more than `slack`."""
    plan = []
    for n, s in enumerate(sorted(sessions.values(), key=lambda s: s.get("createdAt", "")), 1):
        users = [m["content"] for m in s.get("messages", []) if m.get("role") == "user"]
        if users:
            plan.append({"id": f"real-{n}", "item_ids": [str(i) for i in s.get("itemIds") or []],
                         "turns": [{"message": m, "kind": None, "covered": None} for m in users]})
    convs = labelled["conversations"]
    have_c = have_u = 0
    taken = set()
    shuffled = random.Random(seed).sample(range(len(convs)), len(convs))
    counts = {k: (sum(t.get("covered", True) for t in convs[k]["turns"]), sum(not t.get("covered", True) for t in convs[k]["turns"])) for k in shuffled}
    for k in sorted(shuffled, key=lambda k: not counts[k][1]):  # those with uncovered turns first: they are rare
        if have_c >= covered and have_u >= uncovered:
            break
        c, u = counts[k]
        helps = (c and have_c < covered) or (u and have_u < uncovered)
        if helps and have_c + c <= covered + slack and have_u + u <= uncovered + slack:
            taken.add(k)
            have_c, have_u = have_c + c, have_u + u
    plan += [{"id": convs[k]["id"], "item_ids": [], "turns": [{"message": t["message"], "kind": t.get("kind"), "covered": t.get("covered", True)}
                                                            for t in convs[k]["turns"]]} for k in sorted(taken)]
    return plan


def dump_id(dump: dict) -> str:
    """Names these answers: labels made on one dump must not be read against another."""
    return hashlib.sha1(json.dumps([[t["id"], t["answer"]] for t in dump["turns"]]).encode()).hexdigest()[:12]


# ---- dump ----------------------------------------------------------------------

def turn_record(conv: dict, i: int, out: dict, seconds: float) -> dict:
    turn = conv["turns"][i]
    return {
        "id": f"{conv['id']}-t{i}", "conversation": conv["id"], "index": i, "message": turn["message"],
        "kind": turn["kind"], "covered": turn["covered"], "item_ids": conv["item_ids"],
        "reading": out.get("reading"), "answer": out["summary"], "seconds": round(seconds, 1),
        "sources": [{k: c.get(k) for k in ("id", "title", "authors", "year", "item_key")} for c in out.get("citations", [])],
        "passages": [{"source": s["citation_id"], "title": s.get("title"), "page": s.get("page"), "text": s.get("context") or s.get("snippet", "")}
                     for s in out.get("snippets", [])],
    }


def replay(bot, plan: list, dump: dict, save, log=print, clock=time.time, max_failures: int = 3) -> None:
    """Ask every turn of every conversation not yet in the dump, saving after each. A conversation that was
    cut short is asked again from its first turn, since a turn depends on the ones before it."""
    have = {t["id"] for t in dump["turns"]}
    total, n, failures = sum(len(c["turns"]) for c in plan), 0, 0
    for conv in plan:
        ids = [f"{conv['id']}-t{i}" for i in range(len(conv["turns"]))]
        if all(i in have for i in ids):
            n += len(ids)
            continue
        dump["turns"] = [t for t in dump["turns"] if t["conversation"] != conv["id"]]
        for i, turn in enumerate(conv["turns"]):
            n += 1
            started = clock()
            try:
                out = bot.chat(turn["message"], filter_item_ids=conv["item_ids"] or None, session_id=f"answers-{conv['id']}")
                failed = bool(FAILED.match(out["summary"]))
            except Exception as e:  # a model server that is down or a bad answer: say so, go on to the next conversation
                out, failed = {"summary": f"{type(e).__name__}: {str(e)[:100]}"}, True
            rec = turn_record(conv, i, out, clock() - started) if not failed else None
            if failed:
                failures += 1
                log(f"[{n}/{total}] {conv['id']}-t{i}  {clock() - started:5.1f}s  FAILED: {out['summary'][:100]!r} (conversation left out; run again to retry)")
                if failures >= max_failures:
                    raise SystemExit(f"{failures} turns failed in a row; is the model server running? Saved turns are kept.")
                break
            failures = 0
            dump["turns"].append(rec)
            save(dump)
            log(f"[{n}/{total}] {rec['id']}  {rec['seconds']:5.1f}s  {len(rec['sources'])} sources, {len(rec['passages'])} passages, "
                f"{len(rec['answer'].split())} words  {turn['message'][:50]!r}")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    tmp.replace(path)


def dump_cmd(args):
    sessions = json.loads(Path(args.sessions).expanduser().read_text())["sessions"]
    labelled = json.loads(Path(args.turns).expanduser().read_text())
    plan = select(sessions, labelled, args.seed, args.covered, args.uncovered)
    out = Path(args.out).expanduser()
    n_turns = sum(len(c["turns"]) for c in plan)
    print(f"{len(plan)} conversations, {n_turns} turns "
          f"({sum(t['covered'] is True for c in plan for t in c['turns'])} covered, {sum(t['covered'] is False for c in plan for t in c['turns'])} not covered, "
          f"{sum(t['covered'] is None for c in plan for t in c['turns'])} real messages)")
    dump = {"made": date.today().isoformat(), "seed": args.seed, "plan": plan, "turns": []}
    if out.exists():
        dump = json.loads(out.read_text())
        if dump["plan"] != plan:
            raise SystemExit(f"{out} was made from a different selection (seed or counts); use another --out or delete it.")
        print(f"resuming: {len(dump['turns'])} of {n_turns} turns already saved")
    bot = build_bot(args)
    settings = json.loads((PROFILE / "settings.json").read_text())
    providers = settings.get("providers", {})
    provider = args.provider or settings.get("activeProviderId", "ollama")
    model = args.model or (settings.get("activeModel") if provider == settings.get("activeProviderId") else None)
    bot.update_provider_settings(provider, model, {provider: (providers.get(provider) or {}).get("credentials", {})})
    bot.wire_graph()  # chat follows the graph's links; nothing is started
    dump.update(provider=provider, model=bot.provider_manager.get_active_model(), embedding=bot.embedding_model_id)
    print(f"model: {provider} / {dump['model']}")
    started = time.time()
    replay(bot, plan, dump, lambda d: write_json(out, d))
    write_json(out, dump)
    print(f"wrote {out}: {len(dump['turns'])} turns in {(time.time() - started) / 60:.1f} minutes")


# ---- sheet ---------------------------------------------------------------------

def sheet_items(dump: dict, cap: int, seed: int) -> list:
    """The answers to label, each with its sentences and the passages they cite. Whole answers, real
    messages first and the rest in random order, until about `cap` sentences can be labelled."""
    items = []
    for t in dump["turns"]:
        numbers = {p["source"] for p in t["passages"]}
        if not numbers:
            continue  # the application's own "not covered" reply: nothing to compare with
        by_source = {n: [{"text": p["text"], "page": p.get("page")} for p in t["passages"] if p["source"] == n] for n in sorted(numbers)}
        sources = {s["id"]: {"title": s.get("title"), "authors": s.get("authors"), "year": s.get("year")} for s in t["sources"]}
        earlier = [u["message"] for u in dump["turns"] if u["conversation"] == t["conversation"] and u["index"] < t["index"]]
        items.append({"id": t["id"], "question": t["message"], "earlier": earlier, "answer": t["answer"],
                      "sentences": sentence_rows(t["answer"], numbers), "sources": {str(n): sources.get(n, {}) for n in numbers},
                      "passages": {str(n): v for n, v in by_source.items()}, "real": t["conversation"].startswith("real-")})
    order = random.Random(seed).sample(items, len(items))
    chosen, total = [], 0
    for it in sorted(order, key=lambda it: not it["real"]):
        n = sum(s["labelable"] for s in it["sentences"])
        if total < cap and total + n <= cap * 1.1:
            chosen.append(it)
            total += n
    chosen = [it for it in order if it in chosen]
    for it in chosen:  # the passages of this answer the sentence does not cite, for "another shown passage backs it up"
        it["passage_list"] = [{"n": int(n), **p} for n, ps in it["passages"].items() for p in ps]
        it["sentences"] = [{**s, "cites": [str(n) for n in s["cites"]]} for s in it["sentences"]]
        del it["real"], it["answer"]
    return chosen


def build_sheet(dump: dict, cap: int = 250, seed: int = 0) -> str:
    data = {"dump": dump_id(dump), "items": sheet_items(dump, cap, seed)}
    # Nothing in the file may look like a web address, so the text is stored with the first letter escaped.
    blob = json.dumps(data, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026").replace("http", "\\u0068ttp")
    return SHEET.replace("__DATA__", blob)


def sheet_cmd(args):
    dump = json.loads(Path(args.dump).expanduser().read_text())
    html = build_sheet(dump, args.max_sentences, args.seed)
    out = Path(args.out).expanduser() if args.out else Path(args.dump).expanduser().with_suffix(".html")
    out.write_text(html)
    items = json.loads(re.search(r'id="data">(.*?)</script>', html, re.S).group(1))["items"]
    print(f"wrote {out}: {len(items)} answers, {sum(s['labelable'] for it in items for s in it['sentences'])} sentences to label")


SHEET = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Label answers</title>
<style>
:root { color-scheme: light dark; --bg:#fbfaf7; --panel:#fff; --text:#1d1d1b; --muted:#5d5d57; --line:#d6d3ca; --accent:#1c5fa8; --accent-bg:#e5eef8; --done:#2a7a3b; }
@media (prefers-color-scheme: dark) { :root { --bg:#17181a; --panel:#202225; --text:#ececea; --muted:#a9a9a2; --line:#3a3c40; --accent:#8bbcf0; --accent-bg:#26364a; --done:#74c487; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--text); font:17px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif; }
header { position:sticky; top:0; z-index:2; background:var(--bg); border-bottom:1px solid var(--line); padding:10px 20px; }
header .row { display:flex; flex-wrap:wrap; gap:8px 12px; align-items:center; max-width:1200px; margin:0 auto; }
#progress { flex:1 1 320px; margin:0; font-size:15px; color:var(--muted); }
button, .button { font:inherit; font-size:15px; padding:6px 12px; border:1px solid var(--line); border-radius:6px; background:var(--panel); color:var(--text); cursor:pointer; }
button:hover, .button:hover { border-color:var(--accent); }
:focus-visible { outline:3px solid var(--accent); outline-offset:2px; }
#status { max-width:1200px; margin:4px auto 0; font-size:14px; color:var(--muted); min-height:1.3em; }
main { max-width:1200px; margin:0 auto; padding:16px 20px 80px; }
h1 { font-size:21px; margin:8px 0 4px; }
.earlier { color:var(--muted); font-size:15px; margin:0 0 8px; }
.question { font-size:19px; margin:4px 0 16px; padding:10px 14px; background:var(--accent-bg); border-radius:8px; }
.plain { color:var(--muted); margin:10px 0; padding-left:14px; border-left:3px solid var(--line); }
.plain small { display:block; font-size:14px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; margin:14px 0; scroll-margin-top:90px; }
.card.current { border-color:var(--accent); box-shadow:0 0 0 2px var(--accent); }
.card.done { border-left:6px solid var(--done); }
.card:focus { outline:none; }
.sentence { font-size:19px; margin:0 0 12px; }
.cols { display:grid; grid-template-columns:minmax(0,1fr) 300px; gap:18px; }
@media (max-width: 900px) { .cols { grid-template-columns:1fr; } }
.passage { max-width:78ch; }
.passage h3 { font-size:15px; margin:6px 0 2px; color:var(--muted); font-weight:600; }
.passage p { margin:4px 0 10px; white-space:pre-wrap; overflow-wrap:anywhere; }
.missing { font-size:14px; color:var(--muted); }
details { margin-top:10px; font-size:16px; } summary { cursor:pointer; color:var(--accent); }
details .passage { padding:6px 0; border-top:1px solid var(--line); }
fieldset { border:0; padding:0; margin:0 0 12px; }
legend { font-weight:600; font-size:16px; margin-bottom:4px; padding:0; }
.choice { display:flex; gap:8px; align-items:flex-start; margin:3px 0; }
.choice input { margin-top:7px; width:18px; height:18px; flex:none; }
.choice label { cursor:pointer; padding:2px 0; font-size:16px; }
kbd { font:600 13px ui-monospace,monospace; border:1px solid var(--line); border-radius:4px; padding:0 5px; background:var(--bg); }
.hint { font-size:14px; color:var(--muted); }
</style>
</head>
<body>
<header>
  <div class="row">
    <p id="progress" aria-live="polite"></p>
    <button id="prev" type="button">Previous answer</button>
    <button id="next" type="button">Next answer</button>
    <button id="unlabelled" type="button">Go to first unfinished</button>
    <button id="save" type="button">Save labels to file</button>
    <label class="button" for="load">Load labels</label><input id="load" type="file" accept="application/json,.json" hidden>
  </div>
  <div id="status" role="status"></div>
</header>
<main id="main"></main>
<script type="application/json" id="data">__DATA__</script>
<script>
(() => {
const D = JSON.parse(document.getElementById("data").textContent);
const KEY = "answer-labels:" + D.dump;
const SUPPORT = [["full", "Yes, fully"], ["partial", "In part"], ["none", "No"]];
const CITATION = [["right", "Yes, this is the right passage to cite"], ["wrong_other", "No, but another passage shown for this question backs it up"], ["wrong_none", "No, and none of the passages shown backs it up"]];
const ANSWER = [["yes", "Yes"], ["partly", "Partly"], ["no", "No"]];
let S = { sentences: {}, answers: {} };
try { const t = localStorage.getItem(KEY); if (t) S = JSON.parse(t); } catch (e) {}
let ai = 0, cur = 0, steps = [], cards = [];
const $ = (id) => document.getElementById(id);
const el = (tag, props, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) e.setAttribute(k, v);
  for (const k of kids.flat(Infinity)) if (k != null) e.append(k);
  return e;
};
const say = (m) => { $("status").textContent = m; };
const persist = () => { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (e) {} progress(); };
const sid = (it, s) => it.id + "#" + s.i;
const setLabel = (id, field, v) => { (S.sentences[id] = S.sentences[id] || {})[field] = v; persist(); };
const labelOf = (id, field) => (S.sentences[id] || {})[field];
const done = (it, s) => labelOf(sid(it, s), "support") && labelOf(sid(it, s), "citation");

function progress() {
  let n = 0, total = 0, whole = 0;
  for (const it of D.items) {
    for (const s of it.sentences) if (s.labelable) { total++; if (done(it, s)) n++; }
    if (S.answers[it.id]) whole++;
  }
  $("progress").textContent = `Sentences labelled: ${n} of ${total}. Whole answers labelled: ${whole} of ${D.items.length}. Now on answer ${ai + 1} of ${D.items.length}.`;
}

function group(legend, name, opts, current, first, pick) {
  const fs = el("fieldset", {}, el("legend", {}, legend));
  opts.forEach(([v, text], i) => {
    const input = el("input", { type: "radio", name, id: name + "-" + v, value: v });
    if (current === v) input.checked = true;
    input.addEventListener("change", () => pick(v));
    fs.append(el("div", { class: "choice" }, input, el("label", { for: name + "-" + v }, el("kbd", {}, String(first + i)), " " + text)));
  });
  return fs;
}

function passageBlock(it, n, p) {
  const src = it.sources[n] || {};
  const who = [src.title, [src.authors, src.year].filter(Boolean).join(", ")].filter(Boolean).join(" - ");
  return el("div", { class: "passage" }, el("h3", {}, `Source [${n}]${who ? ": " + who : ""}${p.page ? ", page " + p.page : ""}`), el("p", {}, p.text));
}

function sentenceCard(it, s) {
  const id = sid(it, s);
  const shown = s.cites.filter((n) => it.passages[n]);
  const left = el("div", {}, shown.map((n) => it.passages[n].map((p) => passageBlock(it, n, p))));
  const lost = s.cites.filter((n) => !it.passages[n]);
  if (lost.length) left.append(el("p", { class: "missing" }, `Source ${lost.map((n) => "[" + n + "]").join(", ")} was not sent with this question, so there is no passage to show for it.`));
  const others = it.passage_list.filter((p) => !s.cites.includes(String(p.n)));
  if (others.length) left.append(el("details", {}, el("summary", {}, `Other passages shown for this question (${others.length})`), others.map((p) => passageBlock(it, p.n, p))));
  const right = el("div", {},
    group("Does the cited passage back up this sentence?", id + "-support", SUPPORT, labelOf(id, "support"), 1, (v) => setLabel(id, "support", v)),
    group("Is this the right source to cite?", id + "-citation", CITATION, labelOf(id, "citation"), 4, (v) => setLabel(id, "citation", v)));
  right.addEventListener("change", () => card.classList.toggle("done", !!done(it, s)));
  const card = el("section", { class: "card" + (done(it, s) ? " done" : ""), tabindex: "-1", "aria-label": "Sentence " + (s.i + 1) },
    el("p", { class: "sentence" }, s.text), el("div", { class: "cols" }, left, right));
  return card;
}

function render() {
  const it = D.items[ai], main = $("main");
  main.replaceChildren();
  steps = []; cards = [];
  main.append(el("h1", {}, `Answer ${ai + 1} of ${D.items.length}`));
  if (it.earlier.length) main.append(el("p", { class: "earlier" }, "Earlier in this conversation you asked: " + it.earlier.map((q) => "“" + q + "”").join(" then ")));
  main.append(el("p", { class: "question" }, el("strong", {}, "You asked: "), it.question));
  for (const s of it.sentences) {
    if (s.labelable) { const c = sentenceCard(it, s); main.append(c); steps.push(sid(it, s)); cards.push(c); }
    else main.append(el("p", { class: "plain" }, s.text, el("small", {}, s.cites.length ? "Cites a source that was not sent with this question, so it is not labelled." : "No source number, so it is not labelled.")));
  }
  const whole = el("section", { class: "card", tabindex: "-1", "aria-label": "Whole answer" }, group("Does the answer address what you asked?", it.id + "-answer", ANSWER, S.answers[it.id], 1, (v) => { S.answers[it.id] = v; persist(); }));
  main.append(whole); steps.push("answer"); cards.push(whole);
  mark(false); progress();
}

function mark(move) {
  cards.forEach((c, i) => c.classList.toggle("current", i === cur));
  if (move && cards[cur]) { cards[cur].focus({ preventScroll: true }); cards[cur].scrollIntoView({ block: "start" }); }
}
function go(d) {
  cur += d;
  if (cur >= steps.length) { if (ai < D.items.length - 1) { ai++; cur = 0; render(); window.scrollTo(0, 0); return; } cur = steps.length - 1; say("This is the last answer."); }
  if (cur < 0) { if (ai > 0) { ai--; render(); cur = steps.length - 1; } else cur = 0; }
  mark(true); progress();
}
function jump(i) { if (i < 0 || i >= D.items.length) return; ai = i; cur = 0; render(); window.scrollTo(0, 0); }
function choose(i) {
  const id = steps[cur], it = D.items[ai];
  if (id === "answer") { if (i > 3) return; S.answers[it.id] = ANSWER[i - 1][0]; }
  else setLabel(id, i <= 3 ? "support" : "citation", (i <= 3 ? SUPPORT : CITATION)[(i - 1) % 3][0]);
  persist();
  const name = id === "answer" ? it.id + "-answer" : id + "-" + (i <= 3 ? "support" : "citation");
  const value = id === "answer" ? S.answers[it.id] : labelOf(id, i <= 3 ? "support" : "citation");
  const input = document.getElementById(name + "-" + value);
  if (input) { input.checked = true; cards[cur].classList.toggle("done", id !== "answer" && !!(labelOf(id, "support") && labelOf(id, "citation"))); }
}

document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const tag = e.target.tagName;
  if (/^[1-6]$/.test(e.key)) { choose(Number(e.key)); e.preventDefault(); }
  else if (e.key === "Enter" && !["BUTTON", "SUMMARY", "INPUT", "LABEL"].includes(tag) || e.key === "Enter" && tag === "INPUT" && e.target.type === "radio") { go(1); e.preventDefault(); }
  else if (e.key === "ArrowDown" || e.key === "ArrowRight") { go(1); e.preventDefault(); }
  else if (e.key === "ArrowUp" || e.key === "ArrowLeft") { go(-1); e.preventDefault(); }
});
$("prev").addEventListener("click", () => jump(ai - 1));
$("next").addEventListener("click", () => jump(ai + 1));
$("unlabelled").addEventListener("click", () => {
  const i = D.items.findIndex((it) => it.sentences.some((s) => s.labelable && !done(it, s)) || !S.answers[it.id]);
  if (i < 0) say("Everything is labelled."); else { jump(i); const k = steps.findIndex((id, j) => id === "answer" ? !S.answers[D.items[i].id] : !(labelOf(id, "support") && labelOf(id, "citation"))); cur = Math.max(k, 0); mark(true); }
});
$("save").addEventListener("click", () => {
  const blob = new Blob([JSON.stringify({ dump: D.dump, saved: new Date().toISOString(), sentences: S.sentences, answers: S.answers }, null, 1)], { type: "application/json" });
  const a = el("a", { href: URL.createObjectURL(blob), download: "labels-" + D.dump + ".json" });
  document.body.append(a); a.click(); a.remove();
  say("Labels saved to your downloads folder.");
});
$("load").addEventListener("change", async (e) => {
  try {
    const j = JSON.parse(await e.target.files[0].text());
    if (j.dump !== D.dump) { say("These labels were made on a different set of answers, so they were not loaded."); return; }
    const sentences = new Set(D.items.flatMap((it) => it.sentences.filter((s) => s.labelable).map((s) => sid(it, s))));
    const answers = new Set(D.items.map((it) => it.id));
    let n = 0;
    for (const [k, v] of Object.entries(j.sentences || {})) if (sentences.has(k)) { S.sentences[k] = Object.assign(S.sentences[k] || {}, v); n++; }
    for (const [k, v] of Object.entries(j.answers || {})) if (answers.has(k)) { S.answers[k] = v; n++; }
    persist(); render(); say(`Loaded ${n} labels.`);
  } catch (err) { say("That file could not be read as saved labels."); }
  e.target.value = "";
});
if (D.items.length) { render(); } else $("main").textContent = "There are no answers in this file.";
})();
</script>
</body>
</html>
"""


# ---- checkers ------------------------------------------------------------------

def confusion(y: list, s: list, th: float):
    tp = sum(a and b >= th for a, b in zip(y, s))
    fn = sum(a and b < th for a, b in zip(y, s))
    fp = sum((not a) and b >= th for a, b in zip(y, s))
    return tp, fn, fp, len(y) - tp - fn - fp


def wilson(k: int, n: int, z: float = 1.96):
    if not n:
        return None
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return [round(mid - half, 2), round(mid + half, 2)]


def metrics(y: list, s: list, th: float) -> dict:
    """Sensitivity (supported sentences passed), specificity (unsupported ones failed), their mean and Cohen's kappa."""
    tp, fn, fp, tn = confusion(y, s, th)
    n = len(y)
    sens, spec = (tp / (tp + fn) if tp + fn else None), (tn / (tn + fp) if tn + fp else None)
    pe = ((tp + fn) * (tp + fp) + (fp + tn) * (fn + tn)) / (n * n) if n else 0
    return {"threshold": round(th, 4), "n": n, "tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "sensitivity": None if sens is None else round(sens, 3), "sensitivity_ci": wilson(tp, tp + fn),
            "specificity": None if spec is None else round(spec, 3), "specificity_ci": wilson(tn, tn + fp),
            "balanced_accuracy": None if None in (sens, spec) else round((sens + spec) / 2, 3),
            "kappa": round(((tp + tn) / n - pe) / (1 - pe), 3) if n and pe < 1 else None}


def tune(y: list, s: list) -> float:
    """The threshold with the best balanced accuracy on these labels (the middle of two scores; nearest 0.5 on a tie)."""
    xs = sorted(set(s))
    cands = [xs[0] - 1e-6] + [(a + b) / 2 for a, b in zip(xs, xs[1:])] + [xs[-1] + 1e-6] if xs else [0.5]

    def key(th):
        m = metrics(y, s, th)
        return ((m["balanced_accuracy"] or 0), -abs(th - 0.5))
    return max(cands, key=key)


def label_pairs(dump: dict, labels: dict) -> tuple:
    """One row per labelled sentence: its claim, the passages it cites, its support label. Also how many labels matched nothing."""
    turns = {t["id"]: t for t in dump["turns"]}
    rows, lost = [], 0
    for sid_, lab in labels.get("sentences", {}).items():
        turn_id, _, i = sid_.partition("#")
        t = turns.get(turn_id)
        if not t or lab.get("support") not in SUPPORT:
            lost += not t
            continue
        sentences = split_sentences(t["answer"])
        cites = {int(n) for n in CITE.findall(sentences[int(i)])} if int(i) < len(sentences) else set()
        passages = [p["text"] for p in t["passages"] if p["source"] in cites]
        if passages:
            rows.append({"id": sid_, "turn": turn_id, "claim": claim_text(sentences[int(i)]), "passages": passages, "support": lab["support"]})
        else:
            lost += 1
    return rows, lost


def score_rows(rows: list, fn, batch: int = 8) -> list:
    """A checker's score for each row: the best over the passages the sentence cites. `fn` scores [(passage, claim)]."""
    flat = [(k, p, r["claim"]) for k, r in enumerate(rows) for p in r["passages"]]
    scores = []
    for i in range(0, len(flat), batch):
        scores += fn([(p, c) for _, p, c in flat[i:i + batch]])
    best = [float("-inf")] * len(rows)
    for (k, _, _), s in zip(flat, scores):
        best[k] = max(best[k], s)
    return best


def split_halves(turns: list, seed: int) -> tuple:
    order = random.Random(seed).sample(sorted(set(turns)), len(set(turns)))
    half = (len(order) + 1) // 2
    return set(order[:half]), set(order[half:])


def evaluate(rows: list, scores: dict, seed: int) -> dict:
    """Per checker: threshold tuned on one half of the answers, metrics on the other. `scores` maps a checker's name to its scores."""
    tune_set, test_set = split_halves([r["turn"] for r in rows], seed)
    out = {}
    for name, sc in scores.items():
        def part(turns, kinds):
            return [(r, s) for r, s in zip(rows, sc) if r["turn"] in turns and r["support"] in kinds]
        fit = part(tune_set, ("full", "none"))
        y, s = [r["support"] == "full" for r, _ in fit], [x for _, x in fit]
        th = tune(y, s) if y else 0.5
        held = part(test_set, ("full", "none"))
        partial = part(test_set, ("partial",))
        out[name] = {"tuned_on": {"answers": len(tune_set), "pairs": len(fit)},
                     **metrics([r["support"] == "full" for r, _ in held], [x for _, x in held], th),
                     "partial": {"n": len(partial), "passed": sum(x >= th for _, x in partial)}}
        out[name]["reaches_075"] = bool(out[name]["sensitivity"] is not None and out[name]["specificity"] is not None
                                        and out[name]["sensitivity"] >= 0.75 and out[name]["specificity"] >= 0.75)
    return out


def make_checkers(names: list, hf_home) -> dict:
    """The checkers that load: name -> function scoring [(passage, claim)] from 0 to 1. Others are named and skipped."""
    def nli():
        from backend.embed_utils import entailment
        entailment(["a"], "a")  # load now, so a failure is reported here
        return lambda batch: [entailment(split_sentences(p) or [p], c) for p, c in batch]

    def minicheck(repo, t5):
        import torch
        from transformers import AutoModelForSeq2SeqLM, AutoModelForSequenceClassification, AutoTokenizer
        tok = AutoTokenizer.from_pretrained(repo, cache_dir=hf_home)
        model = (AutoModelForSeq2SeqLM if t5 else AutoModelForSequenceClassification).from_pretrained(repo, cache_dir=hf_home).eval()

        def run(batch):
            text = [("predict: " if t5 else "") + tok.eos_token.join(pair) for pair in batch]
            enc = tok(text, max_length=2048 if t5 else 512, truncation=True, padding=True, return_tensors="pt")
            with torch.no_grad():
                if t5:
                    logits = model(**enc, decoder_input_ids=torch.zeros((enc["input_ids"].size(0), 1), dtype=torch.long)).logits[:, 0, :]
                    return torch.softmax(logits[:, [3, 209]], -1)[:, 1].tolist()  # the tokens for "0" and "1"
                return torch.softmax(model(**enc).logits, -1)[:, 1].tolist()
        return run

    makers = {"nli-MiniLM2 (sentence by sentence)": nli,
              "MiniCheck-Flan-T5-Large": lambda: minicheck("lytang/MiniCheck-Flan-T5-Large", True),
              "MiniCheck-RoBERTa-Large": lambda: minicheck("lytang/MiniCheck-RoBERTa-Large", False)}
    keys = {"nli": 0, "flan": 1, "roberta": 2}
    loaded = {}
    for key in names:
        name = list(makers)[keys[key]]
        try:
            loaded[name] = makers[name]()
        except Exception as e:
            print(f"skipped {name}: {type(e).__name__}: {str(e)[:150]}")
    return loaded


def checkers_cmd(args):
    dump = json.loads(Path(args.dump).expanduser().read_text())
    labels = json.loads(Path(args.labels).expanduser().read_text())
    if labels.get("dump") not in (None, dump_id(dump)):
        raise SystemExit("These labels were made on a different dump than this one.")
    rows, lost = label_pairs(dump, labels)
    counts = {k: sum(r["support"] == k for r in rows) for k in SUPPORT}
    print(f"{len(rows)} labelled sentences ({counts['full']} full, {counts['partial']} partial, {counts['none']} none) "
          f"from {len({r['turn'] for r in rows})} answers; {lost} labels matched no cited passage")
    fns = make_checkers(args.checkers, args.hf_home)
    scores, seconds = {}, {}
    for name, fn in fns.items():
        started = time.time()
        scores[name] = score_rows(rows, fn)
        npairs = sum(len(r["passages"]) for r in rows)
        seconds[name] = round((time.time() - started) / max(npairs, 1), 3)
        print(f"scored with {name}: {seconds[name]} s per sentence-passage pair")
    result = evaluate(rows, scores, args.seed)
    for name, m in result.items():
        print(f"\n{name}  (threshold {m['threshold']} tuned on {m['tuned_on']['pairs']} pairs from {m['tuned_on']['answers']} answers; "
              f"held out: {m['n']} pairs)\n  sensitivity {m['sensitivity']} {m['sensitivity_ci']}  ({m['tp']} of {m['tp'] + m['fn']} supported pass)"
              f"\n  specificity {m['specificity']} {m['specificity_ci']}  ({m['tn']} of {m['tn'] + m['fp']} unsupported fail)"
              f"\n  balanced accuracy {m['balanced_accuracy']}   kappa {m['kappa']}"
              f"\n  partial: {m['partial']['passed']} of {m['partial']['n']} pass")
    winners = [n for n, m in result.items() if m["reaches_075"]]
    print("\nReaching 0.75 on both sensitivity and specificity on the held-out half: " + (", ".join(winners) if winners else "none") + "."
          + ("" if result else " No checker could be loaded.") + " (Intervals are 95%; with this few held-out pairs they are wide.)")
    if args.out:
        write_json(Path(args.out).expanduser(), {"pairs": len(rows), "seconds_per_pair": seconds, "seed": args.seed, "checkers": result})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("dump")
    d.add_argument("--turns", default=str(PROFILE / "eval" / "turns.json"))
    d.add_argument("--sessions", default=str(PROFILE / "sessions.json"))
    d.add_argument("--chroma", help="index directory (default: the profile's live index)")
    d.add_argument("--zotero", help="zotero.sqlite path (default: from settings)")
    d.add_argument("--embedding", help="embedding model id (default: from settings)")
    d.add_argument("--provider", help="model provider (default: the profile's)")
    d.add_argument("--model", help="model name (default: the profile's)")
    d.add_argument("--seed", type=int, default=0)
    d.add_argument("--covered", type=int, default=40, help="about this many covered turns")
    d.add_argument("--uncovered", type=int, default=13, help="about this many uncovered turns")
    d.add_argument("--out", default=str(PROFILE / "eval" / f"answers-{date.today().isoformat()}.json"))
    d.set_defaults(fn=dump_cmd)
    h = sub.add_parser("sheet")
    h.add_argument("--dump", required=True)
    h.add_argument("--out", help="default: the dump's name ending .html")
    h.add_argument("--max-sentences", type=int, default=250, help="about this many sentences, whole answers only")
    h.add_argument("--seed", type=int, default=0)
    h.set_defaults(fn=sheet_cmd)
    c = sub.add_parser("checkers")
    c.add_argument("--dump", required=True)
    c.add_argument("--labels", required=True)
    c.add_argument("--hf-home", help="where the MiniCheck models are cached (default: the Hugging Face default)")
    c.add_argument("--checkers", nargs="+", choices=["nli", "flan", "roberta"], default=["nli", "flan", "roberta"])
    c.add_argument("--seed", type=int, default=0, help="seed for the split of answers into tuning and held-out halves")
    c.add_argument("--out")
    c.set_defaults(fn=checkers_cmd)
    args = parser.parse_args()
    args.fn(args)
