"""Score how far the chat's passages reach two papers joined by a link, with the graph off and on.

Companion to eval_turns.py and eval_graph.py. Each question of the multi-hop test set needs two papers
that are connected: the gold papers (Zotero item keys) and the gold passages ("<item_id>:<chunk_idx>").
For each question the chat runs twice, graph off and graph on, and each run is scored on which gold
papers it cites, which gold passages it sends to the answer model, and which cited papers came in
through a link. The model is taken out, as eval_turns does: the rules read the turn, the answer is empty.

    python scripts/eval_multihop.py run --chroma /path/to/copy-of-index --embedding bge-base --out rows.json
    python scripts/eval_multihop.py report --rows rows.json

Graph off is `bot.graph = None` (the same switch eval_graph.py uses: the graph's links are read through
bot.graph, so None means no links); graph on is the bot's own GraphService, as the app wires it. The
floor is the real CHAT_FLOOR, not the one prepare() takes out. Open a COPY of the index, not the live
one: opening an index creates tables in it (see eval_graph.py).

The test set (profile folder, eval/multihop.json): questions[].id, type (says_about, builds_on,
shared_work), question, gold, gold_passages, anchor. Keep the file private.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval_retrieval import PROFILE, add_engine_args, build_bot  # noqa: E402
from eval_turns import prepare  # noqa: E402

WAYS = ("off", "on")


def remember_chunks(bot) -> dict:
    """Wrap bot._with_linked and bot._by_lens so `chunks` maps each passage text the chat's search returns to its
    chunk id. Chat's snippets carry the text but not the id."""
    chunks = {}

    def note(docs, metas):
        for doc, meta in zip(docs, metas):
            if meta.get("item_id") is not None and meta.get("chunk_idx") is not None:
                chunks[doc] = f"{meta['item_id']}:{meta['chunk_idx']}"
        return docs, metas

    with_linked = bot._with_linked

    def linked(*args, **kwargs):
        docs, metas, scores, ids = with_linked(*args, **kwargs)
        note(docs, metas)
        return docs, metas, scores, ids
    bot._with_linked = linked

    if hasattr(bot, "_by_lens"):
        by_lens = bot._by_lens

        def lens(*args, **kwargs):
            docs, metas = by_lens(*args, **kwargs)
            return note(docs, metas)
        bot._by_lens = lens
    return chunks


def row_for(question: dict, way: str, result: dict, chunks: dict) -> dict:
    """One chat result as a row: which gold papers are cited, which gold passages were sent, which cited papers
    came through a link. `chunks` maps passage text to chunk id for the passages this chat call returned."""
    citations = result.get("citations") or []
    snippets = result.get("snippets") or []
    cited = {c.get("item_key") for c in citations}
    sent = {chunks[s["snippet"]] for s in snippets if s.get("snippet") in chunks}
    key_of = {c.get("id"): c.get("item_key") for c in citations}
    gold, gold_passages = question.get("gold") or [], question.get("gold_passages") or []
    return {
        "id": question["id"], "type": question.get("type"), "way": way,
        "sources": len(citations),
        "gold_found": [g for g in gold if g in cited], "gold_missing": [g for g in gold if g not in cited],
        "passages_found": [p for p in gold_passages if p in sent],
        "passages_missing": [p for p in gold_passages if p not in sent],
        "via_graph": sorted({key_of.get(s.get("citation_id")) for s in snippets if s.get("via") == "graph"} - {None}),
        "fixed_reply": bool(result.get("from_app")),
    }


def _share(part: int, whole: int):
    return round(part / whole, 3) if whole else None


def _stats(sub: list) -> dict:
    found = sum(len(r["gold_found"]) for r in sub)
    papers = found + sum(len(r["gold_missing"]) for r in sub)
    passages = sum(len(r["passages_found"]) for r in sub)
    passage_total = passages + sum(len(r["passages_missing"]) for r in sub)
    n = len(sub)
    return {
        "questions": n,
        "any_gold_found": sum(bool(r["gold_found"]) for r in sub),
        "all_gold_found": sum(bool(r["gold_found"]) and not r["gold_missing"] for r in sub),
        "gold_papers_share": _share(found, papers),
        "gold_passages_share": _share(passages, passage_total),
        "fixed_reply": sum(r["fixed_reply"] for r in sub),
        "mean_sources": round(sum(r["sources"] for r in sub) / n, 3) if n else None,
    }


def build_report(rows: list) -> dict:
    """Numbers per way (overall and per type), and the paired comparison of graph on against graph off."""
    out = {}
    types = sorted({r["type"] for r in rows if r["type"] is not None})
    for way in WAYS:
        mine = [r for r in rows if r["way"] == way]
        out[way] = {"overall": _stats(mine), "per_type": {t: _stats([r for r in mine if r["type"] == t]) for t in types}}
    off = {r["id"]: r for r in rows if r["way"] == "off"}
    on = {r["id"]: r for r in rows if r["way"] == "on"}
    more, fewer, same = [], [], []
    for qid in sorted(off.keys() & on.keys()):
        delta = len(on[qid]["gold_found"]) - len(off[qid]["gold_found"])
        (more if delta > 0 else fewer if delta < 0 else same).append(qid)
    out["paired"] = {
        "more": more, "fewer": fewer, "same": same,
        "gold_found_on_via_graph": sum(len(set(r["via_graph"]) & set(r["gold_found"])) for r in on.values()),
    }
    return out


def print_report(report: dict) -> None:
    for way in WAYS:
        for name, s in [("all", report[way]["overall"]), *report[way]["per_type"].items()]:
            print(f"graph {way:3} {name:12} questions {s['questions']:3}  any gold {s['any_gold_found']:3}  "
                  f"all gold {s['all_gold_found']:3}  gold papers {s['gold_papers_share']}  "
                  f"gold passages {s['gold_passages_share']}  fixed reply {s['fixed_reply']}  "
                  f"mean sources {s['mean_sources']}")
    p = report["paired"]
    print(f"paired on vs off: more {len(p['more'])} {p['more']}  fewer {len(p['fewer'])} {p['fewer']}  same {len(p['same'])}")
    print(f"gold papers found with graph on that came through the graph: {p['gold_found_on_via_graph']}")


# ---- commands ------------------------------------------------------------------

def run(args):
    questions = json.loads(Path(args.questions).expanduser().read_text())["questions"]
    bot = build_bot(args)
    bot.wire_graph()  # chat follows the graph's links; nothing is started
    graph = bot.graph
    floor = bot.CHAT_FLOOR  # prepare() sets it to minus infinity; the chat must use the real one
    prepare(bot)
    bot.CHAT_FLOOR = floor
    chunks = remember_chunks(bot)
    rows = []
    for q in questions:
        for way in WAYS:
            bot.graph = graph if way == "on" else None
            chunks.clear()
            result = bot.chat(q["question"], session_id=f"mh-{way}-{q['id']}")
            row = row_for(q, way, result, chunks)
            rows.append(row)
            print(f"{q['id']} {way:3} sources {row['sources']:2}  gold {len(row['gold_found'])}/"
                  f"{len(row['gold_found']) + len(row['gold_missing'])}  passages {len(row['passages_found'])}/"
                  f"{len(row['passages_found']) + len(row['passages_missing'])}  via graph {len(row['via_graph'])}"
                  f"{'  fixed reply' if row['fixed_reply'] else ''}", flush=True)
        Path(args.out).write_text(json.dumps({"rows": rows}, indent=1, ensure_ascii=False, default=str))
    bot.graph = graph
    print(f"wrote {args.out}")


def report(args):
    path = Path(args.rows).expanduser()
    result = build_report(json.loads(path.read_text())["rows"])
    print_report(result)
    out = path.with_name(f"{path.stem}.report.json")
    out.write_text(json.dumps(result, indent=1, ensure_ascii=False))
    print(f"wrote {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run", help="run each question graph off and on, and save the rows")
    p.add_argument("--questions", default=str(PROFILE / "eval" / "multihop.json"))
    add_engine_args(p, depth=False)
    p.add_argument("--out", required=True, help="rows file, written after every question")
    p.set_defaults(fn=run)
    p = sub.add_parser("report", help="print the numbers from a rows file, and write rows.report.json next to it")
    p.add_argument("--rows", required=True)
    p.set_defaults(fn=report)
    args = parser.parse_args()
    args.fn(args)
