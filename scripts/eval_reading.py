"""Does a small local model read a chat turn better than the rules in backend/turn.py?

One closed question per call, thinking off, the answer one word from a list:
  kind       question | overview | wider | sources
  follow-up  continue | new     (later turns only)
Variants scored against the labelled turns (profile folder, eval/turns.json):
  kind:       rules, model, hybrid (rules when a rule pattern matched, model when they fell through to `question`)
  follow-up:  rules (not carries_topic), model, near (model only when the message has 2-4 words of its own)
c01-c40 were used to tune the rules and the prompts; c41-c60 are held out. Look at the held-out
group once, with the prompts frozen:

    .venv/bin/python -u scripts/eval_reading.py --groups dev        # develop on c01-c40 only
    .venv/bin/python -u scripts/eval_reading.py --groups all        # the one held-out run

Replies are cached by prompt hash, so a dropped connection resumes. Raw per-turn rows go to --out.
The state replayed is the chat's: the topic so far (ZoteroChatbot.chat: set on a first turn, or when the
turn is not a `sources` question and carries a topic of its own) and "sources shown" from the first
covered turn on. Both follow the rules' reading, so every variant sees the same state.
"""

import argparse
import hashlib
import json
import math
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import turn  # noqa: E402
from backend.clerk_jobs import KIND_PROMPT  # noqa: E402  (frozen with the job that uses it)

PROFILE = Path.home() / ".zotero-llm" / "profiles" / "default"
OUT = PROFILE / "eval" / "reading"
KINDS = turn.KINDS
FOLLOW = ("continue", "new")

# ---- frozen prompts (written looking at c01-c40 only) ------------------------------------------

FOLLOW_PROMPT = """The topic of a chat so far is: "{topic}"

The person's next message is: "{message}"

Does this message continue the topic or start a new one?
Test: imagine the message typed into a search box with nothing before it.
new: it would still find the right papers, because it names its own subject (a field, method, thing, person or event). This holds even when that subject belongs to the same field as the topic.
continue: it would not, because it leaves out what it is about. It points back with words like it, they, them, this, the research, or it only asks for more, other or different papers, or for a detail about "the" thing already discussed.

Examples with the topic "wind turbine blade fatigue". "how do they inspect the blades?" is continue. "any other papers?" is continue. "how does solar panel degradation get modelled?" is new. "what causes fatigue cracks in composite laminates?" is new, because it names its own subject.

Answer with exactly one word: continue or new. /no_think"""


def kind_prompt(message, topic, shown):
    return KIND_PROMPT.format(topic=topic or "(none yet)", shown="yes" if shown else "no", message=message)


def follow_prompt(message, topic):
    return FOLLOW_PROMPT.format(topic=topic, message=message)


# ---- labels, parsing, scoring -------------------------------------------------------------------

def _plain(text):
    return text.lower().replace("-", "")


def is_follow_up(t):
    """Label: the search phrase needs the conversation's topic. None when topic_has is empty (a sources turn)."""
    pieces = t.get("topic_has") or []
    if not pieces:
        return None
    return any(_plain(p) not in _plain(t["message"]) for p in pieces)


def parse_word(reply, allowed):
    """The one allowed word the reply is, or None. Tolerates case, spaces, an empty think block, trailing punctuation."""
    text = re.sub(r"<think>.*?</think>", "", reply or "", flags=re.S).strip().lower().strip(" \t\n\r.!\"'`*")
    return text if text in allowed else None


def sign_test(wins, losses):
    """Two-sided exact binomial p for wins vs losses (ties left out)."""
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def accuracy(rows, key):
    judged = [r for r in rows if r.get(key) is not None]
    return sum(bool(r[key]) for r in judged), len(judged)


def paired(rows, a, b):
    """(b right & a wrong, a right & b wrong, p) over rows where both are scored."""
    both = [r for r in rows if r.get(a) is not None and r.get(b) is not None]
    wins = sum(bool(r[b]) and not r[a] for r in both)
    losses = sum(bool(r[a]) and not r[b] for r in both)
    return wins, losses, sign_test(wins, losses)


def percentile(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else float("nan")


# ---- the model ----------------------------------------------------------------------------------

class Model:
    def __init__(self, base_url, model, cache_dir, session=None):
        import requests
        self.url, self.model, self.dir = base_url.rstrip("/") + "/v1/chat/completions", model, Path(cache_dir) / "cache"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.http = session or requests.Session()

    def ask(self, prompt):
        """(reply, seconds, was_cached). Seconds are those of the call that filled the cache."""
        key = hashlib.sha256(f"{self.model}\n{prompt}".encode()).hexdigest()
        path = self.dir / f"{key}.json"
        if path.exists():
            d = json.loads(path.read_text())
            return d["reply"], d["seconds"], True
        body = {"model": self.model, "temperature": 0, "max_tokens": 16, "messages": [{"role": "user", "content": prompt}]}
        for attempt in range(4):
            try:
                t0 = time.perf_counter()
                r = self.http.post(self.url, json=body, timeout=60)
                r.raise_for_status()
                seconds = time.perf_counter() - t0
                reply = r.json()["choices"][0]["message"]["content"] or ""
                break
            except Exception as e:  # dropped connection: wait and retry, then stop (the cache keeps what is done)
                if attempt == 3:
                    raise SystemExit(f"model server failed after 4 tries: {type(e).__name__}: {str(e)[:120]}")
                time.sleep(2 * (attempt + 1))
        path.write_text(json.dumps({"prompt": prompt, "reply": reply, "seconds": seconds}))
        return reply, seconds, False


def closed(ask, prompt, allowed):
    """(word or None, raw reply, seconds)."""
    reply, seconds, _ = ask(prompt)
    return parse_word(reply, allowed), reply, seconds


# ---- the replay ---------------------------------------------------------------------------------

def replay(conversation, ask):
    """Rows for one conversation. `ask(prompt) -> (reply, seconds, cached)`."""
    rows, topic, shown = [], "", False
    for i, t in enumerate(conversation["turns"]):
        msg = t["message"]
        rules = turn.read(msg, topic, shown)
        row = {"conversation": conversation["id"], "i": i, "message": msg, "gold_kind": t["kind"], "topic_so_far": topic,
               "shown": shown, "rules_kind": rules["kind"], "calls": [], "secs": []}
        word, raw, secs = closed(ask, kind_prompt(msg, topic, shown), KINDS)
        row.update(model_raw=raw, model_kind=word or rules["kind"], model_kind_unusable=word is None)
        row["calls"].append("kind"); row["secs"].append(secs)
        asked_hybrid = rules["kind"] == "question"
        row["hybrid_kind"] = row["model_kind"] if asked_hybrid else rules["kind"]
        row["hybrid_asked"] = asked_hybrid
        for k in ("rules", "model", "hybrid"):
            row[f"{k}_kind_ok"] = row[f"{k}_kind"] == t["kind"]
        label = is_follow_up(t) if i else None
        row["gold_follow"] = label
        if i:
            own = len(turn.own_terms(msg))
            row["own_terms"] = own
            row["rules_follow"] = not turn.carries_topic(msg)
            word, raw, secs = closed(ask, follow_prompt(msg, topic), FOLLOW)
            row.update(follow_raw=raw, follow_unusable=word is None)
            row["model_follow"] = row["rules_follow"] if word is None else word == "continue"
            row["near_asked"] = 2 <= own <= 4
            row["near_follow"] = row["model_follow"] if row["near_asked"] else row["rules_follow"]
            row["follow_secs"] = secs
            for k in ("rules", "model", "near"):
                row[f"{k}_follow_ok"] = None if label is None else row[f"{k}_follow"] == label
        for k in ("rules", "model", "hybrid"):
            row.setdefault(f"{k}_follow_ok", None)
        if i == 0 or (rules["kind"] != "sources" and turn.carries_topic(msg)):
            topic = turn.bare(rules["topic"])
        shown = shown or bool(t.get("covered", True))
        rows.append(row)
    return rows


def group_of(cid):
    return "heldout" if int(cid[1:]) > 40 else "dev"


# ---- report -------------------------------------------------------------------------------------

def fmt(c):
    return f"{c[0]}/{c[1]} = {c[0] / c[1]:.3f}" if c[1] else "n/a"


def report(rows, out=print):
    groups = {"dev c01-c40": [r for r in rows if group_of(r["conversation"]) == "dev"],
              "held-out c41-c60": [r for r in rows if group_of(r["conversation"]) == "heldout"]}
    groups = {k: v for k, v in groups.items() if v}
    if len(groups) == 2:
        groups["overall"] = rows
    out("\n== accuracy ==")
    kind_v = ["rules_kind_ok", "model_kind_ok", "hybrid_kind_ok"]
    foll_v = ["rules_follow_ok", "model_follow_ok", "near_follow_ok"]
    for title, vs in (("kind (all turns)", kind_v), ("follow-up vs new (later turns with a topic_has)", foll_v)):
        out(f"\n{title}")
        out(f"{'variant':22}" + "".join(f"{g:>26}" for g in groups))
        for v in vs:
            out(f"{v.split('_')[0]:22}" + "".join(f"{fmt(accuracy(rs, v)):>26}" for rs in groups.values()))
    out("\n== kind confusion (gold rows, read-as columns) ==")
    for g, rs in groups.items():
        for v in ("rules", "model", "hybrid"):
            out(f"\n{g} / {v}")
            out(f"{'':10}" + "".join(f"{k:>10}" for k in KINDS))
            for gk in KINDS:
                out(f"{gk:10}" + "".join(f"{sum(r['gold_kind'] == gk and r[f'{v}_kind'] == pk for r in rs):>10}" for pk in KINDS))
    out("\n== follow-up confusion (gold rows: follow-up/own, read-as columns) ==")
    for g, rs in groups.items():
        rs = [r for r in rs if r.get("gold_follow") is not None]
        for v in ("rules", "model", "near"):
            c = {(a, b): sum(r["gold_follow"] is a and r[f"{v}_follow"] is b for r in rs) for a in (True, False) for b in (True, False)}
            out(f"{g} / {v}: gold follow-up -> read follow-up {c[True, True]}, read own {c[True, False]}; gold own -> read follow-up {c[False, True]}, read own {c[False, False]}")
    out("\n== unusable replies (not one of the allowed words; the rules' answer was used) ==")
    out(f"kind: {sum(r['model_kind_unusable'] for r in rows)} of {len(rows)} calls; follow-up: {sum(bool(r.get('follow_unusable')) for r in rows)} of {sum('follow_raw' in r for r in rows)} calls")
    out("\n== seconds per call (as measured when each reply was first fetched) ==")
    ks = [r["secs"][0] for r in rows]
    fs = [r["follow_secs"] for r in rows if "follow_secs" in r]
    for name, xs in (("kind call", ks), ("follow-up call", fs)):
        out(f"{name:16} n={len(xs)} median {statistics.median(xs):.2f}s  p95 {percentile(xs, .95):.2f}s  total {sum(xs):.0f}s")
    out("\n== calls per conversation (mean, max) ==")
    convs = sorted({r["conversation"] for r in rows})
    per = {
        "kind model": [sum(r["conversation"] == c for r in rows) for c in convs],
        "kind hybrid": [sum(r["conversation"] == c and r["hybrid_asked"] for r in rows) for c in convs],
        "follow model": [sum(r["conversation"] == c and "follow_raw" in r for r in rows) for c in convs],
        "follow near": [sum(r["conversation"] == c and r.get("near_asked", False) for r in rows) for c in convs],
    }
    for k, xs in per.items():
        out(f"{k:14} mean {statistics.mean(xs):.2f}  max {max(xs)}")
    out("\n== paired comparison against the rules (wins = variant right, rules wrong) ==")
    for g, rs in groups.items():
        if g == "dev c01-c40":
            continue
        for v, a, b in (("kind model", "rules_kind_ok", "model_kind_ok"), ("kind hybrid", "rules_kind_ok", "hybrid_kind_ok"),
                        ("follow model", "rules_follow_ok", "model_follow_ok"), ("follow near", "rules_follow_ok", "near_follow_ok")):
            w, l, p = paired(rs, a, b)
            out(f"{g:18} {v:13} wins {w:3}  losses {l:3}  sign test p = {p:.3f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--groups", choices=["dev", "all"], default="dev", help="dev = c01-c40 only; all adds the held-out c41-c60")
    ap.add_argument("--turns", default=str(PROFILE / "eval" / "turns.json"))
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    settings = json.loads((PROFILE / "settings.json").read_text())
    provider = settings["providers"]["lmstudio"]["credentials"]["base_url"]
    model = Model(provider, settings["activeModel"], a.out)
    data = json.loads(Path(a.turns).expanduser().read_text())
    convs = [c for c in data["conversations"] if a.groups == "all" or group_of(c["id"]) == "dev"]
    rows = []
    for c in convs:
        rows += replay(c, model.ask)
        print(c["id"], end=" ", flush=True)
    print()
    Path(a.out).mkdir(parents=True, exist_ok=True)
    (Path(a.out) / f"rows-{a.groups}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    report(rows)


if __name__ == "__main__":
    main()
