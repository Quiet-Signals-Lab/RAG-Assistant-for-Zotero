"""Score how chat reads labelled turns and what it finds for them, in-process and without a model.

Companion to eval_chat.py, which needs a running app and a model and checks the answers.
This one stops before the answer: for each turn of each labelled conversation it runs the
chat's own reading and retrieval (the rules' reading, an empty answer in place of the
model's) and scores the kind it was read as, whether the search phrase kept the topic,
whether a paper that answers it was retrieved, and, for a range of floors, how many
questions the library does not cover would be refused and how many it does cover.

    python scripts/eval_turns.py run --out turns-before.json
    python scripts/eval_turns.py run --chroma /path/to/other/index --embedding bge-base
    python scripts/eval_turns.py run --reranker cross-encoder/ettin-reranker-32m-v1 --floors=-4:10:0.5

The labelled turns (profile folder, eval/turns.json): conversations[].turns[], each with
message, kind (question, overview, wider, sources), topic_has (lowercase pieces the search
phrase must contain), gold (item keys that answer it) and covered (false when the library
does not hold it). Keep the file private.
"""

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval_retrieval import PROFILE, add_engine_args, build_bot  # noqa: E402

FLOORS = [x / 2 for x in range(-12, 5)]  # -6.0 … 2.0
NOTHING = float("-inf")


def _plain(text: str) -> str:
    return text.lower().replace("-", "")


def score_turn(turn: dict, out: dict, best) -> dict:
    """One turn's row. `best` is the best reranker score of its search of the whole library,
    None when the turn was kept to attached papers or to the sources discussed (no floor there)."""
    topic = _plain(out["reading"]["topic"])
    gold = turn.get("gold") or []
    found = {c.get("item_key") for c in out.get("citations", [])}
    return {
        "message": turn["message"], "kind": turn["kind"], "read_as": out["reading"]["kind"],
        "kind_ok": out["reading"]["kind"] == turn["kind"],
        "topic": out["reading"]["topic"],
        "topic_ok": all(_plain(w) in topic for w in turn.get("topic_has") or []),
        "gold_hit": (bool(found & set(gold)) if gold else None),
        "covered": turn.get("covered", True), "best": best,
    }


def sweep(rows: list, floors: list) -> list:
    """Per floor: the share of uncovered questions refused, and of covered ones refused with them.
    Wider and sources turns are left out: the first leaves out the papers that matched, the second has no floor."""
    asked = [r for r in rows if r["best"] is not None and r["kind"] in ("question", "overview")]
    groups = {flag: [r["best"] for r in asked if r["covered"] is flag] for flag in (False, True)}

    def refused(scores, floor):
        return round(sum(s < floor for s in scores) / len(scores), 3) if scores else None
    return [{"floor": f, "refused_uncovered": refused(groups[False], f), "refused_covered": refused(groups[True], f)}
            for f in floors]


def rate(rows: list, key: str):
    judged = [r[key] for r in rows if r[key] is not None]
    return round(sum(judged) / len(judged), 3) if judged else None


def summarise(rows: list, floors: list = FLOORS) -> dict:
    confusions = {}
    for r in rows:
        if not r["kind_ok"]:
            confusions[f"{r['kind']} read as {r['read_as']}"] = confusions.get(f"{r['kind']} read as {r['read_as']}", 0) + 1
    return {
        "turns": len(rows), "kind": rate(rows, "kind_ok"), "topic": rate(rows, "topic_ok"),
        "gold_hit": rate([r for r in rows if r["covered"]], "gold_hit"),
        "per_kind": {k: {"n": sum(r["kind"] == k for r in rows), "kind": rate([r for r in rows if r["kind"] == k], "kind_ok")}
                     for k in sorted({r["kind"] for r in rows})},
        "confusions": dict(sorted(confusions.items(), key=lambda kv: -kv[1])),
        "sweep": sweep(rows, floors),
    }


# ---- commands ------------------------------------------------------------------

def prepare(bot) -> dict:
    """The bot with the model taken out: the rules read each turn, the answer is empty, no floor is
    applied, and each turn's best score is noted. Returns the dict the score is written to."""
    from backend import clerk_jobs
    noted = {}
    bot.provider_manager.chat = lambda **kwargs: SimpleNamespace(content="")
    bot.generate_session_title = lambda question, answer: ""
    bot._get_context_char_budget = lambda: 24_000
    bot._read_turn = lambda query, topic, earlier, has_sources: clerk_jobs.read_turn_input(query, topic, earlier, has_sources)["rules"]
    bot.CHAT_FLOOR = NOTHING
    with_linked = bot._with_linked

    def noting(*args, **kwargs):
        docs, metas, scores, linked = with_linked(*args, **kwargs)
        noted["best"] = max((float(s) for s in scores), default=NOTHING)
        return docs, metas, scores, linked
    bot._with_linked = noting
    return noted


def parse_floors(text: str) -> list:
    """'LO:HI:STEP' as a list of floors, for a reranker whose scores fall outside the default -6 to 2."""
    lo, hi, step = (float(x) for x in text.split(":"))
    return [round(lo + i * step, 6) for i in range(int(round((hi - lo) / step)) + 1)]


def run(args):
    labelled = json.loads(Path(args.turns).expanduser().read_text())
    bot = build_bot(args)
    bot.wire_graph()  # chat follows the graph's links; nothing is started
    noted = prepare(bot)
    rows = []
    for conversation in labelled["conversations"]:
        for turn in conversation["turns"]:
            noted.pop("best", None)
            out = bot.chat(turn["message"], session_id=f"eval-{conversation['id']}")
            row = {"conversation": conversation["id"], **score_turn(turn, out, noted.get("best"))}
            rows.append(row)
            mark = "  " if row["kind_ok"] and row["topic_ok"] and row["gold_hit"] is not False else "✗ "
            best = "    -" if row["best"] is None else f"{row['best']:5.1f}"
            print(f"{mark}{row['kind']:8} {row['read_as']:8} {best}  {row['message'][:60]!r} -> {row['topic'][:50]!r}")
    summary = summarise(rows, parse_floors(args.floors) if args.floors else FLOORS)
    print(json.dumps({k: v for k, v in summary.items() if k != "sweep"}, indent=1, ensure_ascii=False))
    print("floor  refused: not covered / covered")
    for s in summary["sweep"]:
        print(f"{s['floor']:5.1f}  {s['refused_uncovered']} / {s['refused_covered']}")
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "turns": rows}, indent=1, ensure_ascii=False, default=str))
        print(f"wrote {args.out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--turns", default=str(PROFILE / "eval" / "turns.json"))
    p.add_argument("--floors", help="floors to sweep as LO:HI:STEP (default -6:2:0.5)")
    add_engine_args(p, depth=False)  # --reranker swaps the model whose scores the floor is applied to
    p.add_argument("--out")
    p.set_defaults(fn=run)
    args = parser.parse_args()
    args.fn(args)
