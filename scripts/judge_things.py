"""Judge the shared things (groups of mentions) blind, and measure how much they move between builds.

Run it on a COPY of the index folder, never the live profile folder. It opens the graph SQLite
read-only, needs neither chromadb nor a model, and reads mention vectors from the graph tables.

    python scripts/judge_things.py snapshot --chroma-path /copy/of/chroma --model bge-base --out a.json
    python scripts/judge_things.py churn a.json b.json            # after a second build or a regroup
    python scripts/judge_things.py sample --chroma-path /copy/of/chroma --model bge-base \\
        --per-stratum 20 --seed 1 --out pairs.csv --key key.json
    # judge pairs.csv by filling the `same` column (yes / no), then
    python scripts/judge_things.py score pairs.csv key.json

`sample` follows Binette et al., who check a clustering by sampling its groups by size and judging
them blind: a pair of mentions from two papers of the same group, and as many control pairs (two
mentions of one kind from different groups, the nearest by vector), shuffled so nothing in
pairs.csv says which were merged. Precision is the share of merged pairs judged the same thing;
the controls show merges that were missed. The judge should be the reader, or a larger model
only after it agrees with the reader on about 100 hand-checked pairs.
"""

import argparse
import csv
import json
import random
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path
from typing import Dict, List, Tuple
from urllib.parse import quote

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.graph.things import sentence_of  # noqa: E402

SIZES = (("2", 2, 2), ("3-5", 3, 5), ("6+", 6, 1 << 62))


def pair_churn(a: Dict[str, str], b: Dict[str, str]) -> float:
    """Of the pairs together in either build, the share together in only one, over mentions in both."""
    both = a.keys() & b.keys()
    pairs = lambda counts: sum(n * (n - 1) // 2 for n in counts.values())  # noqa: E731
    in_a, in_b = Counter(a[m] for m in both), Counter(b[m] for m in both)
    in_both = pairs(Counter((a[m], b[m]) for m in both))
    union = pairs(in_a) + pairs(in_b) - in_both
    return (union - in_both) / union if union else 0.0


def stratify(groups: Dict[str, Tuple[str, List[str]]]) -> Dict[Tuple[str, str], List[str]]:
    strata: Dict[Tuple[str, str], List[str]] = {}
    for gid, (kind, members) in groups.items():
        for name, lo, hi in SIZES:
            if lo <= len(members) <= hi:
                strata.setdefault((kind, name), []).append(gid)
    return strata


def open_store(args) -> sqlite3.Connection:
    if not args.chroma_path or not args.model:
        sys.exit("--chroma-path and --model are needed (a copy of the index folder).")
    path = Path(args.chroma_path) / f"fts_{args.model.replace(':', '-')}.sqlite3"
    if not path.exists():
        sys.exit(f"No graph store at {path}.")
    return sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)


def mentions(conn) -> List[dict]:
    rows = conn.execute("SELECT item_id, kind, wording, item_key, surface, chunk_id, start, vector, group_id FROM graph_mentions "
                        "ORDER BY kind, item_id, wording")
    return [{"key": f"{k}:{ik}:{w}", "item": i, "kind": k, "surface": s or w, "chunk": c, "start": st or 0, "group": g,
             "vector": None if v is None else np.frombuffer(v, dtype=np.float32)}
            for i, k, w, ik, s, c, st, v, g in rows]


def passage(conn, m: dict) -> str:
    row = conn.execute("SELECT text FROM chunk_map WHERE id = ?", (m["chunk"],)).fetchone()
    sentence = sentence_of(row[0], m["start"]) if row and row[0] else ""
    return re.sub(re.escape(m["surface"]), lambda x: f"[[{x.group(0)}]]", sentence, count=1, flags=re.I) \
        if m["surface"].lower() in sentence.lower() else f"{sentence} [[{m['surface']}]]".strip()


def snapshot(args):
    ms = [m for m in mentions(open_store(args)) if m["group"] is not None]
    Path(args.out).write_text(json.dumps({m["key"]: str(m["group"]) for m in ms}, indent=1, ensure_ascii=False))
    print(f"{len(ms)} mentions in {len({m['group'] for m in ms})} groups written to {args.out}")


def churn(args):
    a, b = (json.loads(Path(p).read_text()) for p in (args.a, args.b))
    shared = a.keys() & b.keys()
    print(f"{len(shared)} mentions in both builds")
    print(f"all kinds: {pair_churn(a, b):.1%} of together pairs changed")
    for kind, keys in groupby(sorted(shared), key=lambda k: k.split(":", 1)[0]):
        keys = set(keys)
        print(f"  {kind:10} {pair_churn({k: a[k] for k in keys}, {k: b[k] for k in keys}):.1%}  ({len(keys)} mentions)")


def sample(args):
    conn = open_store(args)
    rng = random.Random(args.seed)
    ms = mentions(conn)
    members = defaultdict(list)
    for m in ms:
        if m["group"] is not None:
            members[m["group"]].append(m)
    strata = stratify({str(g): (v[0]["kind"], [m["key"] for m in v]) for g, v in members.items()})
    pairs = []  # (kind, a, b, merged, stratum)
    for (kind, size), gids in sorted(strata.items()):
        stratum, taken = f"{kind}/{size}", 0
        for gid in rng.sample(gids, len(gids)):
            by_paper = {m["item"]: m for m in rng.sample(members[int(gid)], len(members[int(gid)]))}
            if len(by_paper) < 2:
                continue
            a, b = rng.sample(list(by_paper.values()), 2)
            pairs.append((kind, a, b, True, stratum))
            near = nearest_elsewhere(a, ms)
            if near:
                pairs.append((kind, a, near, False, stratum))
            taken += 1
            if taken == args.per_stratum:
                break
    rng.shuffle(pairs)
    key = {}
    with open(args.out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["pair_id", "kind", "passage_a", "passage_b", "same"])
        for n, (kind, a, b, merged, stratum) in enumerate(pairs, 1):
            pid = f"p{n:04d}"
            w.writerow([pid, kind, passage(conn, a), passage(conn, b), ""])
            key[pid] = {"merged": merged, "stratum": stratum}
    Path(args.key).write_text(json.dumps(key, indent=1))
    print(f"{sum(v['merged'] for v in key.values())} merged and {sum(not v['merged'] for v in key.values())} control pairs "
          f"in {len(strata)} strata; fill the 'same' column of {args.out} (yes or no), then run score")


def nearest_elsewhere(a: dict, ms: List[dict]):
    if a["vector"] is None:
        return None
    pool = [m for m in ms if m["kind"] == a["kind"] and m["vector"] is not None and m["item"] != a["item"]
            and (m["group"] is None or m["group"] != a["group"])]
    if not pool:
        return None
    return pool[int(np.argmax(np.vstack([m["vector"] for m in pool]) @ a["vector"]))]


def score(args):
    key = json.loads(Path(args.key).read_text())
    judged = defaultdict(lambda: {True: [0, 0], False: [0, 0]})  # stratum -> merged -> [judged same, judged]
    for row in csv.DictReader(open(args.pairs, newline="")):
        said = row["same"].strip().lower()
        if said not in ("yes", "y", "1", "true", "no", "n", "0", "false"):
            continue
        if row["pair_id"] not in key:
            sys.exit(f"Pair {row['pair_id']} is not in {args.key}: the key file does not match this pairs file.")
        cell = judged[key[row["pair_id"]]["stratum"]][key[row["pair_id"]]["merged"]]
        cell[0] += said in ("yes", "y", "1", "true")
        cell[1] += 1
    if not judged:
        sys.exit("No pair has a yes or no in the 'same' column yet.")
    pct = lambda c: f"{c[0]}/{c[1]}" + (f" ({c[0] / c[1]:.0%})" if c[1] else "")  # noqa: E731
    print(f"{'stratum':16} {'merged judged same (precision)':34} controls judged same (missed merges)")
    for stratum, cells in sorted(judged.items()):
        print(f"{stratum:16} {pct(cells[True]):34} {pct(cells[False])}")


if __name__ == "__main__":
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--chroma-path", help="a COPY of the index folder")
    common.add_argument("--model", help="the embedding model id the index was built with")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("snapshot", parents=[common])
    p.add_argument("--out", required=True)
    p.set_defaults(run=snapshot)
    p = sub.add_parser("churn", parents=[common])
    p.add_argument("a")
    p.add_argument("b")
    p.set_defaults(run=churn)
    p = sub.add_parser("sample", parents=[common])
    p.add_argument("--per-stratum", type=int, default=20)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", required=True)
    p.add_argument("--key", required=True)
    p.set_defaults(run=sample)
    p = sub.add_parser("score", parents=[common])
    p.add_argument("pairs")
    p.add_argument("key")
    p.set_defaults(run=score)
    args = parser.parse_args()
    args.run(args)
