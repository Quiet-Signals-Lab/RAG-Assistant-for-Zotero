"""Measure what the graph's links add to retrieval, in-process and without a model.

Work on a COPY of the index (opening one creates tables in it):

    cp -c -R ~/.zotero-llm/profiles/default/chroma /path/to/clone
    python scripts/eval_graph.py works --chroma /path/to/clone --embedding bge-base --sample works-sample.txt
    python scripts/eval_graph.py pairs --chroma /path/to/clone --embedding bge-base
    python scripts/eval_graph.py turns --chroma /path/to/clone --embedding bge-base --out turns-graph.json
    python scripts/eval_graph.py search --chroma /path/to/clone --embedding bge-base --out search-graph.json

works   runs the cited-works pass on the clone (GraphBuilder.build_works), times it, counts the works and
        writes a seeded sample of 50 works not in the library, cited by three or more papers, to judge by hand.
pairs   of the pairs of papers the test set (eval/testset.json) marks relevant to one query: how many are
        joined by a citation, by two or more shared works, by either; and the same for every pair in the library.
turns   the labelled chat turns (eval/turns.json, scored as eval_turns.py does) three ways: graph off, graph
        as it was (citations and shared things), graph with shared works. Per way: gold_hit overall and on the
        held-out conversations c41-c60, the turns where the gold paper is found only because of the graph,
        the turns where it is lost, and how many `wider` turns return a passage.
search  the test set's queries, three ways as above: the papers Search's "Connected to these results" proposes,
        and which of them the test set marks relevant to the query.
"""

import argparse
import itertools
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval_retrieval import PROFILE, build_bot  # noqa: E402
from eval_turns import prepare, rate, score_turn  # noqa: E402

HELD_OUT = {f"c{n}" for n in range(41, 61)}
WAYS = ("off", "today", "works")


def open_store(args):
    from backend.graph.store import GraphStore
    from backend.vector_db import ChromaClient
    chroma = ChromaClient(db_path=args.chroma, embedding_model_id=args.embedding or "bge-base")
    return chroma, GraphStore(chroma.fts_path)


def works_command(args):
    from backend.graph.builder import GraphBuilder
    chroma, store = open_store(args)
    started = time.perf_counter()
    GraphBuilder(chroma, store, None).build_works()
    seconds = time.perf_counter() - started
    with store._conn() as conn:
        rows = conn.execute("SELECT w.title, w.owned, COUNT(c.item_id) FROM graph_works w"
                            " JOIN graph_work_cites c ON c.work_id = w.work_id GROUP BY w.work_id ORDER BY w.work_id").fetchall()
    outside = [(t, n) for t, owned, n in rows if not owned and n >= 3]
    print(f"seconds {seconds:.2f}  works {len(rows)}  owned {sum(1 for r in rows if r[1])}  "
          f"outside the library cited by 3+ papers {len(outside)}")
    if args.sample:
        picked = random.Random(args.seed).sample(outside, min(50, len(outside)))
        Path(args.sample).write_text("".join(f"{i:2}. [{n} papers] {t}\n" for i, (t, n) in enumerate(picked, 1)))
        print(f"wrote {args.sample}")


def relevant_pairs(testset):
    pairs = set()
    for q in testset["queries"]:
        ids = sorted({str(it["item_id"]) for it in q["items"] if int(it["grade"]) >= 1})
        pairs.update(frozenset(p) for p in itertools.combinations(ids, 2))
    return pairs


def pairs_command(args):
    from backend.graph.works import shared_works
    _, store = open_store(args)
    testset = json.loads(Path(args.testset).expanduser().read_text())
    cites = {}
    for item_id in store.facts():
        cites[item_id] = {l.b if l.a == item_id else l.a for l in store.links_for(item_id, ["cites"])}
    works = {i: set(shared_works(store, i)) for i in cites}

    def count(pairs):
        by_cite = sum(1 for p in pairs if (a := tuple(p)) and a[1] in cites.get(a[0], ()))
        by_works = sum(1 for p in pairs if (a := tuple(p)) and a[1] in works.get(a[0], ()))
        either = sum(1 for p in pairs if (a := tuple(p)) and (a[1] in cites.get(a[0], ()) or a[1] in works.get(a[0], ())))
        return by_cite, by_works, either

    pairs = relevant_pairs(testset)
    c, w, e = count(pairs)
    print(f"relevant pairs {len(pairs)}: cite {c}  two or more shared works {w}  either {e}")
    ids = list(cites)
    every = {frozenset((a, b)) for a in ids for b in cites[a] | works[a] if b in cites}
    total = len(ids) * (len(ids) - 1) // 2
    c, w, e = count(every)
    print(f"every pair of the library ({total}): cite {c / total:.2%}  works {w / total:.2%}  either {e / total:.2%}")


def swap_works(on: bool):
    """Shared works followed outward by linked() or not, for the measurement only (the app does not follow them)."""
    from backend.graph import service
    service.LINKED_KINDS = ("cites",) + service.THING_KINDS + (("works",) if on else ())


def wire(bot, way: str):
    bot.graph = bot.graph_service if way != "off" else None
    swap_works(way == "works")


def turns_command(args):
    labelled = json.loads(Path(args.turns).expanduser().read_text())
    bot = build_bot(args)
    bot.wire_graph()
    bot.graph_service = bot.graph
    noted = prepare(bot)
    proposed = []
    with_linked = bot._with_linked

    def counting(*a, **kw):
        found = with_linked(*a, **kw)
        proposed.append(len(found[3]))
        return found
    bot._with_linked = counting
    rows = {way: [] for way in WAYS}
    for way in WAYS:
        wire(bot, way)
        for conversation in labelled["conversations"]:
            for turn in conversation["turns"]:
                noted.pop("best", None)
                proposed.clear()
                out = bot.chat(turn["message"], session_id=f"eval-{way}-{conversation['id']}")
                rows[way].append({"conversation": conversation["id"], **score_turn(turn, out, noted.get("best")),
                                  "linked": proposed[-1] if proposed else 0, "passages": len(out.get("snippets", []))})
        print(f"{way} done", flush=True)
    swap_works(False)
    summary = {}
    for way in WAYS:
        r = rows[way]
        covered = [x for x in r if x["covered"]]
        wider = [x for x in r if x["kind"] == "wider"]
        row = {"gold_hit": rate(covered, "gold_hit"), "gold_hit_held_out": rate([x for x in covered if x["conversation"] in HELD_OUT], "gold_hit"),
               "judged": sum(x["gold_hit"] is not None for x in covered), "wider_turns": len(wider),
               "wider_with_a_passage": sum(x["passages"] > 0 for x in wider),
               "turns_with_linked_papers": sum(x["linked"] > 0 for x in r)}
        for base in WAYS[:WAYS.index(way)]:
            pairs = list(zip(rows[base], r))
            row[f"found_only_with_graph_vs_{base}"] = sum(b["gold_hit"] is False and x["gold_hit"] is True for b, x in pairs)
            row[f"lost_vs_{base}"] = sum(b["gold_hit"] is True and x["gold_hit"] is False for b, x in pairs)
        summary[way] = row
    print(json.dumps(summary, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "turns": rows}, indent=1, ensure_ascii=False, default=str))
        print(f"wrote {args.out}")


def search_command(args):
    testset = json.loads(Path(args.testset).expanduser().read_text())
    bot = build_bot(args)
    bot.wire_graph()
    bot.graph_service = bot.graph
    found = {way: [] for way in WAYS}
    for way in ("today", "works"):
        wire(bot, way)
        for q in testset["queries"]:
            res = bot.search(q["query"], use_metadata_filters=True, read_with_model=False)
            found[way].append([str(it["item_id"]) for it in res.get("connected", [])])
        print(f"{way} done", flush=True)
    swap_works(False)
    summary = {}
    for way in ("today", "works"):
        relevant = [{str(it["item_id"]) for it in q["items"] if int(it["grade"]) >= 1} for q in testset["queries"]]
        n = sum(len(f) for f in found[way])
        summary[way] = {"queries": len(testset["queries"]), "connected_per_query": round(n / len(testset["queries"]), 2),
                        "queries_with_any": sum(bool(f) for f in found[way]),
                        "relevant_share": round(sum(i in rel for f, rel in zip(found[way], relevant) for i in f) / n, 3) if n else None}
    added = [[i for i in w if i not in t] for t, w in zip(found["today"], found["works"])]
    relevant = [{str(it["item_id"]) for it in q["items"] if int(it["grade"]) >= 1} for q in testset["queries"]]
    n = sum(len(a) for a in added)
    summary["added_by_shared_works"] = {
        "per_query": round(n / len(testset["queries"]), 2), "total": n,
        "relevant_share": round(sum(i in rel for a, rel in zip(added, relevant) for i in a) / n, 3) if n else None}
    print(json.dumps(summary, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "connected": found}, indent=1))
        print(f"wrote {args.out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, fn in (("works", works_command), ("pairs", pairs_command), ("turns", turns_command), ("search", search_command)):
        p = sub.add_parser(name)
        p.add_argument("--chroma", required=True, help="a COPY of the index directory")
        p.add_argument("--zotero", help="zotero.sqlite path (default: from settings)")
        p.add_argument("--embedding", help="embedding model id (default: from settings)")
        p.add_argument("--testset", default=str(PROFILE / "eval" / "testset.json"))
        p.add_argument("--turns", default=str(PROFILE / "eval" / "turns.json"))
        p.add_argument("--out")
        p.add_argument("--sample")
        p.add_argument("--seed", type=int, default=7)
        p.set_defaults(fn=fn)
    args = parser.parse_args()
    args.fn(args)
