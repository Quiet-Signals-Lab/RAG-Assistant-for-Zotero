"""Score the desk's retrieval against a test set, in-process (no running app needed).

Companion to eval_ranking.py, which goes through the API. This one builds the
pipeline directly, so it can run against a *copy* of the index with uncommitted
code, which is how a chunking change is measured before it costs anyone a reindex.

    python scripts/eval_retrieval.py run --out run-before.json
    python scripts/eval_retrieval.py run --chroma /path/to/other/index --out run-after.json
    python scripts/eval_ranking.py compare run-before.json run-after.json

Two flags try a different engine setting without touching the app's defaults:
--depth N sets how many passages Search retrieves and reranks (DESK_RETRIEVAL_K and DESK_RERANK_K
on the bot, both N; the app's own 100 and 60 are left as they are when it is not given), and
--reranker NAME swaps the cross-encoder the app's rerank function uses (raw logits, as the app's).
A new reranker's scores are on another scale, so `calibrate` refits the band cut-offs for it.

The test set (profile folder, eval/testset.json) adds to eval_ranking's judgments:
"passage" queries name the page their answer is on, so passage-level hits are
scored too, and every query's displayed passages are checked for junk (reference
lists, boilerplate) and broken words (line-break hyphens, ligatures) that the
PDF pipeline should not have let through.
"""

import argparse
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval_ranking import fit_platt, key_of, mean, ranked, score_query  # noqa: E402

PROFILE = Path("~/.zotero-llm/profiles/default").expanduser()
TOP_ITEMS = 10

# ---- passage-quality heuristics ------------------------------------------------
from backend.chunking import looks_like_references  # noqa: E402

_BOILERPLATE = re.compile(r"Downloaded from|All rights reserved|©|Copyright \d|Creative Commons|Terms (?:of|and) "
                          r"(?:Use|Conditions)|This content downloaded|For personal use only", re.I)
_BROKEN = re.compile(r"[a-z]-\s*\n\s*[a-z]|[\ufb00-\ufb06]")


def passage_flags(text: str) -> dict:
    return {
        "junk": looks_like_references(text) or bool(_BOILERPLATE.search(text)),
        "broken": bool(_BROKEN.search(text)),
        "midsentence": text[:1].islower(),
    }


# ---- scoring -------------------------------------------------------------------

def score(q: dict, res: dict) -> dict:
    keys = [e["key"] for e in ranked(res)]
    grades = {it["key"]: int(it["grade"]) for it in q["items"]}
    # a harder query is reported under what makes it hard (eval/testset_hard.json), the rest under their intent
    row = {"query": q["query"], "intent": q.get("hard") or q["intent"], **score_query(keys, grades),
           "hit@10": int(any(grades.get(k, 0) >= 1 for k in keys[:TOP_ITEMS])),
           "ms": res.get("timing_ms", {}).get("total")}
    shown = [p for it in res["items"][:TOP_ITEMS] for p in it.get("passages", [])]
    flags = [passage_flags(p["text"]) for p in shown]
    for name in ("junk", "broken", "midsentence"):
        row[f"{name}@10"] = round(sum(f[name] for f in flags) / len(flags), 3) if flags else None
    if q.get("target"):
        target = q["target"]
        pages = [p.get("page") for it in res["items"][:TOP_ITEMS] if key_of(it) == target["key"]
                 for p in it.get("passages", [])]
        row["page_hit"] = int(any(p and abs(p - target["page"]) <= 1 for p in pages))
        # The desk's extract is what the reader sees first: did the best passage come from the right page?
        first = next((it for it in res["items"] if key_of(it) == target["key"]), None)
        row["extract_page_hit"] = int(bool(first and first.get("passages")
                                           and first["passages"][0].get("page")
                                           and abs(first["passages"][0]["page"] - target["page"]) <= 1))
    return row


FUSED_DEPTHS = (20, 30, 40, 60, 100)
BANDS = ("strong", "good", "weak", "see_also")
METRICS = ("ndcg@10", "p@5", "rr", "hit@10", "page_hit", "extract_page_hit", "junk@10", "broken@10", "midsentence@10",
           "listed", *BANDS, "rerank_n", "rerank_ms",
           *(f"fused_{m}@{n}" for n in FUSED_DEPTHS for m in ("hit", "recall")))


def percentile(values: list, q: float):
    """Nearest-rank percentile (q in 0..1) of the non-empty `values`."""
    values = sorted(values)
    return values[max(0, math.ceil(q * len(values)) - 1)]


def search_stats(res: dict, trace: dict, grades: dict, key_for) -> dict:
    """What the list holds per band, how many passages the first rerank call scored and how long it took,
    and how many of the judged papers sat in the first N passages of the fused list before reranking."""
    row = {"listed": len(res["items"]), **{b: sum(it.get("band") == b for it in res["items"]) for b in BANDS},
           "scores": [round(float(it["score"]), 3) for it in res["items"] if "score" in it]}  # to re-band with other cut-offs
    calls = trace.get("rerank") or []
    if calls:  # the first call is Search's own; later ones are the connected papers' passages
        row["rerank_n"], row["rerank_ms"] = calls[0][0], round(calls[0][1])
        row["rerank_ms_all"] = round(sum(ms for _, ms in calls))
    fused = (trace.get("fused") or [None])[0]
    if fused:
        metas = (fused.get("metadatas") or [[]])[0]
        keys = key_for([m.get("item_id") for m in metas])
        wanted = {k for k, g in grades.items() if g >= 1}
        for n in FUSED_DEPTHS:
            found = {k for k in keys[:n] if k in wanted}
            row[f"fused_hit@{n}"] = int(bool(found))
            row[f"fused_recall@{n}"] = round(len(found) / len(wanted), 3) if wanted else None
    return row


def summarise(rows: list) -> dict:
    out = {}
    for intent in ["all"] + sorted({r["intent"] for r in rows}):
        sub = [r for r in rows if intent == "all" or r["intent"] == intent]
        out[intent] = {m: mean([r.get(m) for r in sub]) for m in METRICS if any(r.get(m) is not None for r in sub)}
        out[intent]["n"] = len(sub)
    ms = sorted(r["ms"] for r in rows if r.get("ms") is not None)
    out["all"]["median_ms"] = ms[len(ms) // 2] if ms else None
    for name in ("rerank_ms", "listed", *BANDS):
        vals = [r[name] for r in rows if r.get(name) is not None]
        if vals:
            out["all"][f"{name}_median"] = statistics.median(vals)
            out["all"][f"{name}_p95"] = percentile(vals, 0.95)
    return out


# ---- commands ------------------------------------------------------------------

def rss_mb() -> float:
    return round(int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())])) / 1024, 1)


def build_bot(args):
    settings = json.loads((PROFILE / "settings.json").read_text())
    from backend.interface import ZoteroChatbot
    bot = ZoteroChatbot(
        db_path=args.zotero or settings["zoteroPath"],
        chroma_path=args.chroma or settings["chromaPath"],
        embedding_model_id=args.embedding or settings.get("embeddingModel", "bge-base"),
        storage_path=settings.get("pdfStoragePath") or None,
    )
    if getattr(args, "depth", None):
        bot.DESK_RETRIEVAL_K = bot.DESK_RERANK_K = args.depth
    if getattr(args, "reranker", None):
        use_reranker(args.reranker)
    return bot


def use_reranker(name: str):
    """Make the app's rerank function score with `name` (raw logits, 512 tokens, as the app's MiniLM)."""
    import torch
    from sentence_transformers import CrossEncoder
    from backend import embed_utils
    before, started = rss_mb(), time.perf_counter()
    model = CrossEncoder(name, device=embed_utils.model_device(), max_length=512, activation_fn=torch.nn.Identity())
    embed_utils._get_reranker = lambda: model
    model.predict([["warm", "up"]] * 8, batch_size=8, show_progress_bar=False)
    print(f"reranker {name}: loaded in {time.perf_counter() - started:.1f}s, resident {before} -> {rss_mb()} MB")


def instrument(bot, trace: dict):
    """Record each rerank call (passages scored, ms) and each fused list the hybrid search returns, in `trace`."""
    import backend.interface as iface
    real_rerank, real_fused = iface.rerank_passages, bot.chroma.query_hybrid_rrf

    def rerank(query, passages, top_k=None):
        started = time.perf_counter()
        out = real_rerank(query, passages, top_k=top_k)
        trace.setdefault("rerank", []).append((len(passages), (time.perf_counter() - started) * 1000))
        return out

    def fused(*args, **kwargs):
        out = real_fused(*args, **kwargs)
        trace.setdefault("fused", []).append(out)
        return out

    iface.rerank_passages, bot.chroma.query_hybrid_rrf = rerank, fused


def run(args):
    testset = json.loads(Path(args.testset).expanduser().read_text())
    bot = build_bot(args)
    trace = {}
    instrument(bot, trace)
    bot.search(testset["queries"][0]["query"], use_metadata_filters=True, read_with_model=False)  # loads what loads on first use
    cache = {}

    def key_for(item_ids):
        missing = [i for i in set(item_ids) if i is not None and i not in cache]
        if missing:
            cache.update({i: (c or {}).get("item_key") or f"id:{i}" for i, c in bot.zlib.get_bibliographic(missing).items()})
        return [cache.get(i, f"id:{i}") for i in item_ids]

    rows = []
    for q in testset["queries"]:
        trace.clear()
        started = time.perf_counter()
        res = bot.search(q["query"], use_metadata_filters=True, read_with_model=False)
        res.setdefault("timing_ms", {})["total"] = round((time.perf_counter() - started) * 1000)
        row = score(q, res)
        row.update(search_stats(res, trace, {it["key"]: int(it["grade"]) for it in q["items"]}, key_for))
        rows.append(row)
        page = f"page {row['page_hit']}/{row['extract_page_hit']}  " if "page_hit" in row else ""
        print(f"  ndcg {row['ndcg@10'] if row['ndcg@10'] is not None else '-':>5}  rr {row['rr']:.2f}  {page}"
              f"junk {row['junk@10'] if row['junk@10'] is not None else '-':>5}  {row['query'][:70]!r}")
    summary = summarise(rows)
    for intent, s in summary.items():
        print(f"{intent:10} " + "  ".join(f"{k} {v}" for k, v in s.items()))
    import resource
    meta = {"depth": args.depth, "reranker": args.reranker, "rss_mb": rss_mb(),
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2 ** 20, 1)}
    print("process:", meta)
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "meta": meta, "queries": rows}, indent=1, ensure_ascii=False))
        print(f"wrote {args.out}")


def calibrate(args):
    """Platt scaling of the reranker's logit on judged items, as eval_ranking.py calibrate, in-process."""
    import math
    testset = json.loads(Path(args.testset).expanduser().read_text())
    bot = build_bot(args)
    xs, ys = [], []
    for q in testset["queries"]:
        grades = {it["key"]: int(it["grade"]) for it in q["items"]}
        # Topic and scoped queries were judged over the whole collection, so an unlisted
        # item is a negative there; passage queries judged only their target item.
        whole = q["intent"] in ("topic", "scoped")
        for it in bot.search(q["query"], use_metadata_filters=True, read_with_model=False)["items"]:
            grade = grades.get(key_of(it), 0 if whole else None)
            if grade is not None:
                xs.append(float(it["score"]))
                ys.append(1 if grade >= 1 else 0)
    a, b = fit_platt(xs, ys)
    print(f"Fitted on {len(xs)} judged items ({sum(ys)} relevant): P(relevant) = sigmoid({a:.3f} * score + {b:.3f})")
    for band, p in (("strong", 0.8), ("good", 0.5), ("weak", 0.2)):
        print(f"  {band:7} P >= {p}: score >= {(math.log(p / (1 - p)) - b) / a:.2f}")
    print("Compare with BAND_CUTOFFS in backend/desk.py before changing them.")


def add_engine_args(parser, depth=True):
    """The flags that say which index and engine setting a script runs against (shared with eval_turns.py)."""
    parser.add_argument("--chroma", help="index directory (default: the profile's live index)")
    parser.add_argument("--zotero", help="zotero.sqlite path (default: from settings)")
    parser.add_argument("--embedding", help="embedding model id (default: from settings)")
    parser.add_argument("--reranker", help="cross-encoder model id to rerank with instead of the app's (default: the app's)")
    if depth:
        parser.add_argument("--depth", type=int, help="passages Search retrieves and reranks (default: the app's 100 retrieved, 60 kept)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--testset", default=str(PROFILE / "eval" / "testset.json"))
    add_engine_args(p)
    p.add_argument("--out")
    p.set_defaults(fn=run)
    c = sub.add_parser("calibrate")
    c.add_argument("--testset", default=str(PROFILE / "eval" / "testset.json"))
    add_engine_args(c)
    c.set_defaults(fn=calibrate)
    args = parser.parse_args()
    args.fn(args)
