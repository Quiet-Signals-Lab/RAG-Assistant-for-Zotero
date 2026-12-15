"""Would the KEEP_SOURCE job drop sources a turn needed? Measured on the labelled conversations, before it is wired into chat.

KEEP_SOURCE asks a small model, about one source's best passage, whether it is about what the turn asked
(yes or no). It can only remove a source. Three steps:

  collect  No model. Runs every labelled turn through the chat's own reading and retrieval (as eval_turns
           does, but keeping the real CHAT_FLOOR) and writes one row per source of each turn: its best
           passage, that passage's reranker score, and whether the turn is labelled as answered by it.
  ask      The model. Runs KEEP_SOURCE on every row of the chosen groups (dev = c01-c40, held = c41-c60),
           caches each model answer by prompt, and writes the keep/drop answer and the seconds per call.
  report   Tables over the asked rows, for dev, held and all: removals by group of source and by score
           band, what each "ask only below X" rule would remove and leave, and the cost in calls.

    python scripts/eval_sources.py collect --chroma DIR --embedding bge-base --out rows.json
    python scripts/eval_sources.py ask --rows rows.json --cache DIR --out asked.json [--groups dev|held|all] [--prompt-file FILE]
    python scripts/eval_sources.py report --asked asked.json

Writes rows.json and asked.json wherever --out says (keep them in the profile's eval folder or a scratch
folder: they hold passages from the library). The report also goes to asked.report.json next to the input.
"""

import argparse
import dataclasses
import hashlib
import json
import math
import statistics
import sys
import time
from collections import Counter, OrderedDict
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval_retrieval import PROFILE, add_engine_args, build_bot, percentile  # noqa: E402
from eval_turns import prepare  # noqa: E402
from backend import clerk_jobs  # noqa: E402

BANDS = (0.0, 1.8, 5.4)  # score cut-offs of the bands (the reranker's raw logits)
BAND_NAMES = ("[floor, 0)", "[0, 1.8)", "[1.8, 5.4)", "5.4 and up", "no score")
RULES = (0.0, 1.8, 5.4, math.inf)  # "ask only below X"
GROUPS = ("answers", "uncovered", "other")
DEV_LAST = 40  # c01-c40 are dev, c41 onward held out


# ---- pure functions ------------------------------------------------------------

def split_of(conversation_id: str) -> str:
    return "held" if int(conversation_id[1:]) > DEV_LAST else "dev"


def best_passage(snippets: list, scores: dict):
    """(snippet, score) of a source's best passage: the highest remembered score. A passage whose text is
    not in `scores` has score None and ranks last; if none is scored, the first passage is taken."""
    scored = [s for s in snippets if scores.get(s.get("snippet")) is not None]
    if not scored:
        return snippets[0], None
    best = max(scored, key=lambda s: scores[s["snippet"]])
    return best, scores[best["snippet"]]


def group_of_source(row: dict) -> str:
    """answers: the turn's gold list names this source. uncovered: the turn is not covered by the library. other: the rest."""
    if row["gold"]:
        return "answers"
    return "other" if row["covered"] else "uncovered"


def band_of(score):
    if score is None:
        return "no score"
    lo, mid, hi = BANDS
    if score < lo:
        return BAND_NAMES[0]
    if score < mid:
        return BAND_NAMES[1]
    if score < hi:
        return BAND_NAMES[2]
    return BAND_NAMES[3]


def turn_rows(conversation_id: str, index: int, label: dict, out: dict, scores: dict):
    """The rows (one per source) and the turn record for one labelled turn's chat result."""
    gold = label.get("gold") or []
    covered = label.get("covered", True)
    cites = {c["id"]: c for c in out.get("citations", [])}
    by_source = OrderedDict()
    for snippet in out.get("snippets", []):
        by_source.setdefault(snippet["citation_id"], []).append(snippet)
    rows = []
    for cid, snippets in by_source.items():
        best, score = best_passage(snippets, scores)
        cite = cites.get(cid, {})
        item_key = cite.get("item_key")
        rows.append({
            "conversation": conversation_id, "turn": index, "message": label["message"],
            "question": (out.get("reading") or {}).get("topic", ""), "kind": label.get("kind"), "covered": covered,
            "source": cid, "item_key": item_key, "title": cite.get("title") or best.get("title") or "",
            "passage": best["snippet"], "score": score, "n_passages": len(snippets),
            "gold": bool(item_key) and item_key in gold,
        })
    turn = {"conversation": conversation_id, "turn": index, "covered": covered, "has_gold": bool(gold), "sources": len(rows)}
    return rows, turn


def is_asked(row: dict, limit: float) -> bool:
    """Under "ask only below limit", a source is asked unless its score is known to be at or above the limit
    (a source with no score cannot be shown to be above it, so it is asked)."""
    return row["score"] is None or row["score"] < limit


def is_removed(row: dict, limit: float = math.inf) -> bool:
    return is_asked(row, limit) and row["keep"] is False


def _share(n, d):
    return round(n / d, 3) if d else None


def rule_stats(rows: list, turns: list, limit: float) -> dict:
    """Table 3 and the seconds part of table 4 for one rule. `rows` are asked rows, `turns` the turns of the same group."""
    by_turn = {}
    for r in rows:
        by_turn.setdefault((r["conversation"], r["turn"]), []).append(r)
    gold = [r for r in rows if group_of_source(r) == "answers"]
    uncovered = [r for r in rows if group_of_source(r) == "uncovered"]
    lost_gold = left_unc = left_cov = with_unc = with_cov = 0
    for t in turns:
        mine = by_turn.get((t["conversation"], t["turn"]), [])
        gold_rows = [r for r in mine if r["gold"]]
        if t["has_gold"] and gold_rows and all(is_removed(r, limit) for r in gold_rows):
            lost_gold += 1
        if t["sources"] > 0 and mine and all(is_removed(r, limit) for r in mine):
            if t["covered"]:
                left_cov += 1
            else:
                left_unc += 1
        if t["sources"] > 0:
            if t["covered"]:
                with_cov += 1
            else:
                with_unc += 1
    asked = [r for r in rows if is_asked(r, limit)]
    removed_gold = sum(is_removed(r, limit) for r in gold)
    removed_unc = sum(is_removed(r, limit) for r in uncovered)
    return {
        "asked_per_turn": round(len(asked) / len(turns), 3) if turns else None,
        "answers_removed": removed_gold, "answers_total": len(gold), "answers_removed_share": _share(removed_gold, len(gold)),
        "uncovered_sources_removed": removed_unc, "uncovered_sources_total": len(uncovered),
        "uncovered_removed_share": _share(removed_unc, len(uncovered)),
        "gold_turns_lost": lost_gold,
        "uncovered_turns_left_empty": left_unc, "uncovered_turns_with_sources": with_unc,
        "covered_turns_left_empty": left_cov, "covered_turns_with_sources": with_cov,
        "seconds_per_turn": round(sum(r["seconds"] for r in asked) / len(turns), 3) if turns else None,
    }


def report_tables(rows: list, turns: list) -> dict:
    """Every number the report prints, for asked rows (rows with a keep answer) and the turns they came from."""
    rows = [r for r in rows if r.get("keep") is not None]
    by_group = {}
    for g in GROUPS:
        sub = [r for r in rows if group_of_source(r) == g]
        removed = sum(is_removed(r) for r in sub)
        by_group[g] = {"sources": len(sub), "removed": removed, "share": _share(removed, len(sub))}
    by_band = {}
    for b in BAND_NAMES:
        by_band[b] = {}
        for g in GROUPS:
            sub = [r for r in rows if group_of_source(r) == g and band_of(r["score"]) == b]
            removed = sum(is_removed(r) for r in sub)
            by_band[b][g] = {"sources": len(sub), "removed": removed, "share": _share(removed, len(sub))}
    secs = [r["seconds"] for r in rows]
    calls = {"calls": len(rows), "model": sum(r["via"] == "model" for r in rows),
             "fallback": sum(r["via"] == "fallback" for r in rows),
             "fallback_reasons": dict(Counter(r["reason"] or "-" for r in rows if r["via"] == "fallback")),
             "median_s": round(statistics.median(secs), 3) if secs else None,
             "p95_s": round(percentile(secs, 0.95), 3) if secs else None}
    return {"by_group": by_group, "by_band": by_band,
            "rules": {("inf" if x == math.inf else str(x)): rule_stats(rows, turns, x) for x in RULES},
            "calls": calls}


# ---- commands ------------------------------------------------------------------

def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    tmp.replace(path)


def note_scores(bot, noted: dict) -> None:
    """Wrap bot._with_linked so noted["scores"] holds each returned passage text's score, for the call whose
    passages the turn is answered from (the last one)."""
    with_linked = bot._with_linked

    def noting(*args, **kwargs):
        docs, metas, scores, linked = with_linked(*args, **kwargs)
        noted["scores"] = {doc: float(s) for doc, s in zip(docs, scores)}
        return docs, metas, scores, linked
    bot._with_linked = noting


def prepare_keeping_floor(bot) -> dict:
    """eval_turns.prepare (no model, rules reading), then the real CHAT_FLOOR put back, so the turns read here
    are the ones the app would answer."""
    floor = bot.CHAT_FLOOR
    noted = prepare(bot)
    bot.CHAT_FLOOR = floor
    note_scores(bot, noted)
    return noted


def collect(args):
    labelled = json.loads(Path(args.turns).expanduser().read_text())
    bot = build_bot(args)
    bot.wire_graph()
    noted = prepare_keeping_floor(bot)
    out_path = Path(args.out).expanduser()
    rows, turns = [], []
    for conv in labelled["conversations"]:
        for index, label in enumerate(conv["turns"]):
            noted.pop("scores", None)
            out = bot.chat(label["message"], session_id=f"src-{conv['id']}")
            new_rows, turn = turn_rows(conv["id"], index, label, out, noted.get("scores", {}))
            rows += new_rows
            turns.append(turn)
        save_json(out_path, {"rows": rows, "turns": turns})
        print(f"{conv['id']}: {len(conv['turns'])} turns, {sum(t['sources'] for t in turns if t['conversation'] == conv['id'])} sources")
    print(f"wrote {out_path}: {len(rows)} sources over {len(turns)} turns")


def model_clerk():
    """The app's clerk on the profile's model, set up as eval_answers.dump_cmd sets its bot up (no index needed)."""
    from backend.clerk import Clerk
    from backend.model_providers import ProviderManager
    settings = json.loads((PROFILE / "settings.json").read_text())
    provider = settings.get("activeProviderId", "ollama")
    creds = (settings.get("providers", {}).get(provider) or {}).get("credentials", {})
    clerk = Clerk(ProviderManager(active_provider_id=provider, active_model=settings.get("activeModel"),
                                  credentials={provider: creds}))
    clerk.allow_cloud = True  # as the chat's own clerk
    return clerk


def keep_job(prompt_file=None):
    """KEEP_SOURCE, or the same job with the prompt text from a file (same placeholders as KEEP_PROMPT)."""
    if not prompt_file:
        return clerk_jobs.KEEP_SOURCE
    text = Path(prompt_file).expanduser().read_text()
    return dataclasses.replace(clerk_jobs.KEEP_SOURCE, prompt=lambda d: text.format(
        question=d["question"], title=d["title"] or "Untitled", passage=d["passage"]))


def ask_rows(rows: list, job, clerk, cache: Path, save=None, log=print) -> list:
    """Each row with its KEEP_SOURCE answer. Model answers are cached by hash of (model, full prompt), so a
    rerun with the same prompt asks nothing again; fallbacks (timeout, malformed, no model) are not cached."""
    cache.mkdir(parents=True, exist_ok=True)
    done = []
    started = time.perf_counter()
    for n, row in enumerate(rows, 1):
        data = clerk_jobs.keep_source_input(row["question"], row["title"], row["passage"])
        key = hashlib.sha256(f"{clerk.model()}\n{job.prompt(data)}".encode()).hexdigest()
        path = cache / f"{key}.json"
        if path.exists():
            hit, cached = json.loads(path.read_text()), True
        else:
            res = clerk.run(job, data)
            hit, cached = {"keep": res.value, "via": res.source, "reason": res.reason, "seconds": res.ms / 1000}, False
            if res.source == "model":
                path.write_text(json.dumps(hit))
        done.append({**row, **hit, "cached": cached})
        if n % 20 == 0:
            log(f"{n}/{len(rows)} rows, {time.perf_counter() - started:.0f}s")
            if save:
                save(done)
    return done


def ask(args):
    data = json.loads(Path(args.rows).expanduser().read_text())
    keep = (lambda cid: args.groups == "all" or split_of(cid) == args.groups)
    rows = [r for r in data["rows"] if keep(r["conversation"])]
    turns = [t for t in data["turns"] if keep(t["conversation"])]
    clerk = model_clerk()
    if not clerk.available():
        print("warning: no model is available to the clerk; every answer will be a fallback")
    job = keep_job(args.prompt_file)
    out = Path(args.out).expanduser()

    def save(done):
        save_json(out, {"model": clerk.model(), "groups": args.groups, "prompt_file": args.prompt_file,
                        "turns": turns, "rows": done})
    done = ask_rows(rows, job, clerk, Path(args.cache).expanduser(), save)
    save(done)
    print(f"wrote {out}: {len(done)} rows ({sum(r['via'] == 'model' for r in done)} model answers, "
          f"{sum(r['via'] == 'fallback' for r in done)} fallbacks, {sum(r['cached'] for r in done)} from cache)")


def _pct(x):
    return "-" if x is None else f"{100 * x:.1f}%"


def _print_tables(name: str, t: dict, out=print):
    out(f"\n===== {name} =====")
    out("1. by group of source (removed = the model says no)")
    for g in GROUPS:
        v = t["by_group"][g]
        out(f"   {g:10} sources {v['sources']:5}  removed {v['removed']:5}  share {_pct(v['share'])}")
    out("2. by score band and group (removed / sources, share)")
    for b in BAND_NAMES:
        cells = "   ".join(f"{g} {t['by_band'][b][g]['removed']}/{t['by_band'][b][g]['sources']} {_pct(t['by_band'][b][g]['share'])}"
                            for g in GROUPS)
        out(f"   {b:12} {cells}")
    out("3. ask only below X")
    for x, s in t["rules"].items():
        out(f"   below {x:>4}: asked per turn {s['asked_per_turn']}  answering removed {s['answers_removed']}/{s['answers_total']} "
            f"({_pct(s['answers_removed_share'])})  uncovered removed {_pct(s['uncovered_removed_share'])}  "
            f"gold turns lost {s['gold_turns_lost']}  uncovered turns emptied {s['uncovered_turns_left_empty']}"
            f"/{s['uncovered_turns_with_sources']}  covered turns emptied {s['covered_turns_left_empty']}"
            f"/{s['covered_turns_with_sources']}")
    c = t["calls"]
    out(f"4. calls: {c['calls']} ({c['model']} model answers, {c['fallback']} fallbacks {c['fallback_reasons']}); "
        f"median {c['median_s']}s, p95 {c['p95_s']}s")
    out("   seconds added per turn: " + "  ".join(f"below {x} {s['seconds_per_turn']}" for x, s in t["rules"].items()))


def report(args):
    data = json.loads(Path(args.asked).expanduser().read_text())
    tables = {}
    for name in ("dev", "held", "all"):
        rows = [r for r in data["rows"] if name == "all" or split_of(r["conversation"]) == name]
        turns = [t for t in data["turns"] if name == "all" or split_of(t["conversation"]) == name]
        tables[name] = report_tables(rows, turns)
        if rows:
            _print_tables(name, tables[name])
        else:
            print(f"\n===== {name} =====\nno asked rows")
    path = Path(args.asked).expanduser()
    save_json(path.with_suffix(".report.json"), tables)
    print(f"wrote {path.with_suffix('.report.json')}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="the sources each labelled turn gets, with no model")
    c.add_argument("--turns", default=str(PROFILE / "eval" / "turns.json"))
    add_engine_args(c, depth=False)
    c.add_argument("--out", required=True)
    c.set_defaults(fn=collect)
    a = sub.add_parser("ask", help="KEEP_SOURCE's answer for each row, from the model")
    a.add_argument("--rows", required=True, help="rows.json from collect")
    a.add_argument("--cache", required=True, help="folder for the cached answers")
    a.add_argument("--out", required=True)
    a.add_argument("--groups", choices=["dev", "held", "all"], default="dev")
    a.add_argument("--prompt-file", help="text to use in place of KEEP_PROMPT (same placeholders: {question} {title} {passage})")
    a.set_defaults(fn=ask)
    r = sub.add_parser("report", help="tables over the asked rows")
    r.add_argument("--asked", required=True, help="asked.json from ask")
    r.set_defaults(fn=report)
    args = parser.parse_args()
    args.fn(args)
