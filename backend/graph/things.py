"""Shared things (methods, datasets, sources...): the rules, and the builder that applies them with a model.

The rules need no model: what a model is asked to choose from (candidate phrases), which kinds merge by
wording alone, how mentions cluster, and the caps that keep a build to about a day for 1,000 papers.
ThingBuilder then asks a model to pick each paper's mentions and to confirm which of them are the same thing.
"""

import heapq
import itertools
import logging
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import numpy as np

from backend.clerk import Job, Result
from backend.clerk_jobs import _SENTENCE
from backend.embed_utils import get_embeddings_batch
from backend.graph.citations import norm
from backend.graph.store import GraphStore, Mention, ReviewPair, _unit

logger = logging.getLogger(__name__)

# shortcut: starting values for a 4B model at about 3 s a call (docs/DESK_CLERK.md medians), so about 42 s
# a paper and 12 h for 1,000; set them from scripts/time_things.py on the reader's machine
PASSAGES_PER_PAPER = 5
MAX_CANDIDATES = 12
MENTIONS_PER_PASSAGE = 4
DESCRIBE_PER_PAPER = 6
SAME_CHECKS_PER_PAPER = 3
KIND_OF_PER_PAPER = 1
NEIGHBOURS = 16
SAME_SET = 9
KIND_OF_CANDIDATES = 5
MERGE_THRESHOLD = 0.82
REVIEW_BAND = 0.06
THING_MIN_PAPERS = 2
REVIEW_PAGE = 20

LOOK_FOR: List[Dict] = [
    {"key": "methods", "kinds": ("method", "problem"), "on": True,
     "phrase": "we propose method approach model algorithm using use trained task problem"},
    {"key": "data", "kinds": ("dataset", "measure", "software"), "on": True,
     "phrase": "dataset corpus benchmark data measure metric score accuracy evaluation software tool library implemented"},
    {"key": "sources", "kinds": ("source", "person", "place", "period"), "on": False,
     "phrase": "archive collection manuscript letters records papers held source edition century"},
]
DEFAULT_LOOK_FOR = {g["key"]: g["on"] for g in LOOK_FOR}

STOP = ("We", "In", "The", "A", "An", "This", "That", "These", "Our", "Table", "Figure", "Fig", "Section", "Appendix", "Equation")
_STOP_LOWER = {w.lower() for w in STOP}
_CUES = ("using", "use", "uses", "used", "trained on", "based on", "evaluated on", "tested on", "compared against",
         "compared with", "compare against", "compare with", "against", "via", "applying")
_CUE_END = frozenset("and or to for on in of with which that as by from is are was were at than".split())

_ACRONYM = re.compile(r"(?<![\w-])[\w-]*[A-Z][\w-]*[A-Z][\w-]*(?![\w-])")
_CAP = r"(?<![\w-])[A-Z][a-z]+(?:-[A-Za-z][a-z]+)*(?![\w-])"
_CAP_RUN = re.compile(rf"{_CAP}(?:\s+(?:(?:of|and|the|for)\s+)*{_CAP})+")
_LEADING_STOP = re.compile(rf"(?:(?:{'|'.join(STOP)})\s+(?:(?:of|and|the|for)\s+)*)+")
_CUE = re.compile(rf"\b(?:{'|'.join(sorted((c.replace(' ', r'\s+') for c in _CUES), key=len, reverse=True))})\s+", re.I)
_ARTICLE = re.compile(r"(?:the|a|an)\s+", re.I)
_WORD = re.compile(r"\w[\w-]*")
_SPACE = re.compile(r"\s+")


def kinds_for(look_for: Dict[str, bool]) -> Tuple[str, ...]:
    return tuple(k for g in LOOK_FOR if look_for.get(g["key"], DEFAULT_LOOK_FOR[g["key"]]) for k in g["kinds"])


def exact_only(kind: str, wording: str) -> bool:
    """Whether things of this kind merge only when their wording is identical."""
    return kind in ("dataset", "person", "place", "period") or (kind == "source" and any(c.isdigit() for c in wording))


def wording(surface: str) -> str:
    w = norm(surface)
    return w.split(" ", 1)[1] if w.split(" ", 1)[0] in ("the", "a", "an") and " " in w else w


def _cue_spans(text: str) -> List[Tuple[int, int]]:
    spans = []
    for m in _CUE.finditer(text):
        pos = m.end()
        art = _ARTICLE.match(text, pos)
        pos = art.end() if art else pos
        start = end = None
        for _ in range(4):
            w = _WORD.match(text, pos)
            if not w or w.group().lower() in _CUE_END:
                break
            start = w.start() if start is None else start
            end = w.end()
            gap = _SPACE.match(text, end)
            if not gap:  # punctuation or the end of the text
                break
            pos = gap.end()
        if start is not None:
            spans.append((start, end))
    return spans


def _run_spans(text: str) -> List[Tuple[int, int]]:
    spans = []
    for m in _CAP_RUN.finditer(text):
        lead = _LEADING_STOP.match(m.group())
        start = m.start() + (lead.end() if lead else 0)
        if len(re.findall(_CAP, text[start:m.end()])) >= 2:
            spans.append((start, m.end()))
    return spans


def candidate_phrases(text: str) -> List[str]:
    """Phrases of the passage a model may pick from: acronym-like tokens, runs of capitalised words, and words after a cue."""
    spans = [m.span() for m in _ACRONYM.finditer(text)] + _run_spans(text) + _cue_spans(text)
    kept, seen = [], set()
    for i, (s, e) in enumerate(spans):
        if any(s2 <= s and e <= e2 and ((s2, e2) != (s, e) or j < i) for j, (s2, e2) in enumerate(spans) if j != i):
            continue
        w = wording(text[s:e])
        if len(w) < 2 or w in _STOP_LOWER or w in seen:
            continue
        seen.add(w)
        kept.append((s, e))
    return [text[s:e] for s, e in sorted(kept)[:MAX_CANDIDATES]]


def sentence_of(text: str, start: int) -> str:
    lo, hi = 0, len(text)
    for m in _SENTENCE.finditer(text):
        if m.end() <= start:
            lo = m.end()
        elif m.start() >= start:
            hi = m.start()
            break
    return text[lo:hi][:300]


def thing_id(key: Tuple[str, str, str]) -> str:
    item_key, kind, text = key
    return f"{kind}:{item_key}:{text}"


def parse_thing_id(text: str) -> Optional[Tuple[str, str, str]]:
    kind, _, rest = text.partition(":")
    item_key, _, wording_ = rest.partition(":")  # the wording may itself hold colons
    return (item_key, kind, wording_) if kind and item_key and wording_ else None


def effective_groups(mentions: List[Tuple[str, str, str, Optional[int]]],
                     corrections: List[Dict]) -> Dict[Tuple[str, str, str], str]:
    """Each kept mention's thing id once the reader's corrections (oldest first) are laid over the model's groups."""
    fresh = iter(range(len(mentions) + 1, 1 << 62))
    label = {(k, kind, w): ("g", g) if g is not None else ("m", next(fresh)) for k, kind, w, g in mentions}

    def present(refs) -> List[Tuple[str, str, str]]:
        return [t for t in ((r["item_key"], r["kind"], r["wording"]) for r in refs) if t in label]

    # a stored row that is malformed is skipped, so a hand-edited file cannot break every read
    for c in corrections:
        try:
            if c.get("kind") == "not_this":
                m = c["mention"]
                label.pop((m["item_key"], m["kind"], m["wording"]), None)
        except (KeyError, TypeError, AttributeError):
            continue
    for c in corrections:
        try:
            if c.get("kind") not in ("same", "different"):
                continue
            a, b = present(c["a"]), present(c["b"])
            theirs = {label[t] for t in b}
            if c["kind"] == "same" and a:
                target = label[a[0]]
                for t, lab in label.items():
                    if lab in theirs:
                        label[t] = target
            elif c["kind"] == "different":
                split: Dict[Tuple, Tuple] = {}  # one new label per group left, so mentions that were together stay together
                for t in a:
                    if label[t] in theirs:
                        label[t] = split.setdefault(label[t], ("m", next(fresh)))
        except (KeyError, TypeError, AttributeError):
            continue
    first: Dict[Tuple, Tuple[str, str, str]] = {}
    for t in label:
        lab = label[t]
        if lab not in first or (t[0], t[2]) < (first[lab][0], first[lab][2]):
            first[lab] = t
    return {t: thing_id(first[lab]) for t, lab in label.items()}


def cluster(vectors: np.ndarray, wordings: List[str], must: Iterable[Tuple[int, int]] = (),
            cannot: Iterable[Tuple[int, int]] = (), exact: Optional[List[bool]] = None,
            threshold: float = MERGE_THRESHOLD, band: float = REVIEW_BAND,
            neighbours: int = NEIGHBOURS) -> Tuple[List[List[int]], List[Tuple[int, int, float]]]:
    """Group mentions by average linkage at a strict threshold, the reader's links laid over the vectors.

    Returns the groups (sorted members, ordered by first index) and, for pairs of final groups whose
    average falls in [threshold - band, threshold), (i, j, score) with i, j the groups' first indices.
    """
    n = len(wordings)
    exact = list(exact) if exact is not None else [False] * n
    gid = list(range(n))  # a group is named by its first index
    members: Dict[int, List[int]] = {i: [i] for i in range(n)}
    bad: Dict[int, set] = {i: set() for i in range(n)}  # groups the reader keeps apart
    adj: Dict[int, set] = {i: set() for i in range(n)}  # groups joined by a candidate pair
    ver = [0] * n
    sums: Dict[int, np.ndarray] = {}
    count = [0 if exact[i] else 1 for i in range(n)]

    def merge(a: int, b: int) -> int:
        keep, drop = min(a, b), max(a, b)
        for m in members[drop]:
            gid[m] = keep
        members[keep] += members.pop(drop)
        for r in bad.pop(drop):
            bad[r].discard(drop)
            bad[r].add(keep)
            bad[keep].add(r)
        for r in adj.pop(drop):
            adj[r].discard(drop)
            if r != keep:
                adj[r].add(keep)
                adj[keep].add(r)
        adj[keep].discard(drop)
        count[keep] += count[drop]
        if drop in sums:
            sums[keep] = sums[keep] + sums.pop(drop) if keep in sums else sums.pop(drop)
        ver[keep] += 1
        return keep

    for x, y in cannot:
        if x != y and 0 <= x < n and 0 <= y < n:
            bad[gid[x]].add(gid[y])
            bad[gid[y]].add(gid[x])
    first_of: Dict[str, int] = {}
    links = [(x, y) for x, y in must if 0 <= x < n and 0 <= y < n]
    links += [(first_of.setdefault(w, i), i) for i, w in enumerate(wordings)]  # the reader's links come first
    for x, y in links:
        a, b = gid[x], gid[y]
        if a != b and b not in bad[a]:
            merge(a, b)

    ne = np.array([i for i in range(n) if not exact[i]], dtype=int)
    if len(ne):
        v = np.asarray(vectors, dtype=float)[ne]
        v = v / np.where((norms := np.linalg.norm(v, axis=1, keepdims=True)) > 0, norms, 1.0)
        for i, row in zip(ne, v):
            g = gid[i]
            sums[g] = sums[g] + row if g in sums else row.copy()
        g = np.array([gid[i] for i in ne])
        k = min(neighbours, len(ne) - 1)
        for lo in range(0, len(ne), 1000):
            sims = v[lo:lo + 1000] @ v.T
            # Neighbours come from outside the row's own seeded group, so a wording with many mentions still reaches its synonyms.
            sims[g[lo:lo + len(sims), None] == g[None, :]] = -np.inf
            if k > 0:
                for r, cols in enumerate(np.argpartition(-sims, k - 1, axis=1)[:, :k]):
                    a = gid[ne[lo + r]]
                    for c in cols:
                        b = gid[ne[c]]
                        if a != b:
                            adj[a].add(b)
                            adj[b].add(a)

    def average(a: int, b: int) -> float:
        return float(sums[a] @ sums[b]) / (count[a] * count[b])

    def pairs_of(a: int):
        return [(b, average(a, b)) for b in adj[a] if b not in bad[a] and count[a] and count[b]]

    heap = [(-s, a, b, ver[a], ver[b]) for a in adj for b, s in pairs_of(a) if a < b]
    heapq.heapify(heap)
    while heap:
        neg, a, b, va, vb = heapq.heappop(heap)
        if -neg < threshold:
            break
        if a not in members or b not in members or ver[a] != va or ver[b] != vb or b in bad[a]:
            continue
        keep = merge(a, b)
        for c, s in pairs_of(keep):
            lo_, hi_ = min(keep, c), max(keep, c)
            heapq.heappush(heap, (-s, lo_, hi_, ver[lo_], ver[hi_]))

    near = sorted((a, b, s) for a in adj for b, s in pairs_of(a) if a < b and threshold - band <= s < threshold)
    return [sorted(members[g]) for g in sorted(members)], near


# ---------------------------------------------------------------------- #
# The "things" model step: find each paper's mentions and place them     #
# ---------------------------------------------------------------------- #

Key = Tuple[str, str, str]  # (item_key, kind, wording), as corrections name a mention


def _key(m: Mention) -> Key:
    return m.item_key, m.kind, m.wording


def _links(corrections: List[Dict]) -> Tuple[Dict[Key, Set[Key]], Dict[Key, Set[Key]], Set[Key]]:
    """The reader's must links (same), cannot links (different) and set-aside mentions (not_this)."""
    must: Dict[Key, Set[Key]] = defaultdict(set)
    cannot: Dict[Key, Set[Key]] = defaultdict(set)
    hidden: Set[Key] = set()

    def ref(r: Dict) -> Key:
        return r["item_key"], r["kind"], r["wording"]

    for c in corrections:
        try:  # a malformed row is skipped, as in effective_groups
            if c.get("kind") == "not_this":
                hidden.add(ref(c["mention"]))
            elif c.get("kind") in ("same", "different"):
                a, b = [ref(r) for r in c["a"]], [ref(r) for r in c["b"]]
                if c["kind"] == "same":
                    for x in a + b:
                        must[x].update(k for k in a + b if k != x)
                else:
                    for x in a:
                        for y in b:
                            cannot[x].add(y)
                            cannot[y].add(x)
        except (KeyError, TypeError, AttributeError):
            continue
    return must, cannot, hidden


def _answered(result: Result) -> bool:
    return result.source == "model" or result.reason.startswith("not_needed")


def _papers(ms: List[Mention]) -> int:
    return len({m.item_id for m in ms})


def _named(ms: List[Mention]) -> Mention:
    """The member whose surface is the group's name: its most common surface."""
    name = Counter(m.surface for m in ms).most_common(1)[0][0]
    return next(m for m in ms if m.surface == name)


def _mean(ms: List[Mention]) -> Optional[np.ndarray]:
    vs = [m.vector for m in ms if m.vector is not None]
    return _unit(np.sum(vs, axis=0)) if vs else None


class Stopped(Exception):
    """The reader stopped the regroup (or Pause, or a switch of profile did): nothing of the kind in hand is written."""


class ThingBuilder:
    """Finds the methods, datasets, sources and so on that each paper names, and places each into a shared thing.
    Nothing a model writes is kept: Pick mentions and Same thing choose from lists, and the line Describe
    mention writes is only embedded."""

    def __init__(self, chroma, store: GraphStore, ask: Callable[[Job, Dict[str, Any]], Result],
                 corrections: Callable[[], Any] = lambda: None,
                 embed: Optional[Callable[[List[str]], List[np.ndarray]]] = None):
        self.chroma, self.store, self.ask, self.corrections = chroma, store, ask, corrections
        self.embed = embed or (lambda texts: get_embeddings_batch(texts, model_id=chroma.embedding_model_id))
        self.look_for: Dict[str, bool] = dict(DEFAULT_LOOK_FOR)
        self.error = ""  # why the last regroup stopped
        self._lock = threading.Lock()  # one writer of mentions and groups at a time
        self._regroup = threading.Lock()
        self._stop = threading.Event()  # set while a regroup is running; ends it before its next model call
        self._thread: Optional[threading.Thread] = None

    def stop(self) -> None:
        """End a running regroup without writing the kind in hand; kinds already written stay."""
        if self.regrouping:
            self._stop.set()

    def wait(self, timeout: Optional[float] = None) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    @property
    def regrouping(self) -> bool:
        return self._regroup.locked()

    def forget_progress(self) -> None:
        self.store.forget("things")

    def _ask(self, job: Job, data: Dict[str, Any]) -> Result:
        if self._stop.is_set():  # before the call, so an answer the cache would serve stops it too
            raise Stopped()
        result = self.ask(job, data)
        if result.reason.startswith(("no_model", "provider_error")):
            from backend.graph.aspects import ModelUnavailable  # here: aspects imports jobs, which imports this module
            raise ModelUnavailable(result.reason)
        return result

    def _rows(self) -> List[Dict]:
        c = self.corrections()
        return c.all() if c is not None else []

    def _shown(self, ms: List[Mention], texts: Dict[str, str]) -> List[Dict[str, str]]:
        """Each mention as its surface and the sentence it sits in, for a model to compare."""
        missing = list(dict.fromkeys(m.chunk_id for m in ms if m.chunk_id not in texts))
        if missing:
            texts.update({c: "" for c in missing})
            texts.update({c: text for c, (text, _) in self.chroma._hydrate(missing).items()})
        return [{"surface": m.surface, "passage": sentence_of(texts[m.chunk_id], m.start)} for m in ms]

    def _broader(self, kind: str, groups: Dict[Any, List[Mention]], targets: List[Any],
                 texts: Dict[str, str]) -> List[Tuple[Any, Any]]:
        """(narrower, broader) for each target the model calls a kind of another thing of at least two papers."""
        info = {g: (set(_named(ms).wording.split()), _mean(ms)) for g, ms in groups.items()
                if _papers(ms) >= THING_MIN_PAPERS}
        found = []
        for g in targets:
            words, mean = set(_named(groups[g]).wording.split()), _mean(groups[g])

            def order(c):  # names whose words are all in this one's first ("BERT" for "fine-tuned BERT"), then by meaning
                other = info[c][1]
                return not info[c][0] <= words, -float(other @ mean) if other is not None and mean is not None else 0.0

            cands = sorted((c for c in info if c != g), key=order)[:KIND_OF_CANDIDATES]
            if not cands:
                continue
            shown = self._shown([_named(groups[x]) for x in [g, *cands]], texts)
            answer = self._ask(jobs.KIND_OF, jobs.kind_of_input(kind, shown[0], shown[1:])).value
            if answer:
                found.append((g, cands[answer - 1]))
        return found

    # -- one paper ---------------------------------------------------------

    def build_item(self, item_id: str) -> bool:
        """Find one paper's mentions and place them. False when a stand-in answer was used, so the builder asks
        again on a later run. Without a model it raises ModelUnavailable before anything is written."""
        with self._lock:
            return self._build(item_id)

    def _build(self, item_id: str) -> bool:
        facts = self.store.facts([item_id]).get(item_id)
        kinds = kinds_for(self.look_for)
        if facts is None or not kinds:
            return True
        ranked = [self.chroma.query_bm25(g["phrase"], k=PASSAGES_PER_PAPER, item_ids={item_id})
                  for g in LOOK_FOR if self.look_for.get(g["key"], g["on"])]
        texts = {h["id"]: h["document"] for hits in itertools.zip_longest(*ranked) for h in hits if h}
        passages = list(texts.items())[:PASSAGES_PER_PAPER]

        answered, any_model = True, False
        found: Dict[Tuple[str, str], Mention] = {}
        for chunk_id, text in passages:
            result = self._ask(jobs.PICK_MENTIONS, jobs.pick_mentions_input(text, kinds))
            answered = answered and _answered(result)
            any_model = any_model or _answered(result)
            for p in result.value:
                key = (p["kind"], wording(p["surface"]))
                if key in found or p["kind"] not in kinds:
                    continue
                at = re.search(r"\s+".join(map(re.escape, p["surface"].split())), text)  # the input was clipped
                found[key] = Mention(item_id, p["kind"], key[1], item_key=facts.item_key, surface=p["surface"],
                                     chunk_id=chunk_id, start=at.start() if at else 0, end=at.end() if at else 0,
                                     role=p["role"])
        if passages and not any_model:  # all stand-ins: keep what the paper already has rather than replace it with nothing
            return False
        mentions = list(found.values())
        todo = [m for m in mentions if not exact_only(m.kind, m.wording)][:DESCRIBE_PER_PAPER]
        lines = [self._ask(jobs.DESCRIBE_MENTION, jobs.describe_mention_input(m.surface, texts[m.chunk_id])).value
                 for m in todo]
        if todo:  # the line is only embedded, never kept
            for m, v in zip(todo, self.embed([f"{m.surface}: {line}" for m, line in zip(todo, lines)])):
                m.vector = _unit(v)

        must, cannot, hidden = _links(self._rows())
        fresh = itertools.count(-1, -1)  # new groups, numbered below zero until they are written
        reviews: List[ReviewPair] = []
        broader: List[Tuple[int, int]] = []
        checks, kind_of_left = 0, KIND_OF_PER_PAPER
        for kind in dict.fromkeys(m.kind for m in mentions):
            others = [m for m in self.store.mentions(kinds=[kind]) if m.item_id != item_id]
            groups: Dict[int, List[Mention]] = defaultdict(list)
            for m in others:
                if m.group_id is not None:
                    groups[m.group_id].append(m)
            before = {g: _papers(ms) for g, ms in groups.items()}
            by_key = {_key(m): m for m in others}
            near = [m for m in others if m.vector is not None]
            vectors = np.stack([m.vector for m in near]) if near else None
            for m in (x for x in mentions if x.kind == kind):
                key = _key(m)
                if key in hidden:  # the reader set it aside: no group
                    continue
                linked = next((by_key[k].group_id for k in must.get(key, ()) if k in by_key and by_key[k].group_id is not None), None)
                bad = {by_key[k].group_id for k in cannot.get(key, ()) if k in by_key}
                same_words = {g for g, ms in groups.items() if any(x.wording == m.wording for x in ms)}
                if linked is not None:
                    m.group_id = linked
                elif len(same_words) == 1 and not same_words & bad and not self._split(groups[next(iter(same_words))], m.wording, cannot):
                    m.group_id = next(iter(same_words))
                else:
                    m.group_id = next(fresh)
                    best = None if exact_only(kind, m.wording) or m.vector is None or vectors is None else \
                        self._nearest(m.vector, near, vectors, groups, bad)
                    if best and best[0] >= MERGE_THRESHOLD and checks < SAME_CHECKS_PER_PAPER:
                        checks += 1
                        score, g = best
                        reps: Dict[str, Mention] = {}
                        for x in sorted(groups[g], key=lambda x: -float(x.vector @ m.vector) if x.vector is not None else 1.0):
                            reps.setdefault(x.wording, x)
                        shown_ = list(reps.values())[:SAME_SET - 1]
                        shown = self._shown([m] + shown_, texts)
                        result = self._ask(jobs.SAME_THING, jobs.same_thing_input(kind, shown[0], shown[1:]))
                        if not _answered(result):  # a stand-in is not a "no": the paper is asked again later
                            answered, m.group_id = False, None
                        elif 2 * len(result.value) >= len(shown_):
                            m.group_id = g
                    elif best and best[0] >= MERGE_THRESHOLD - REVIEW_BAND and best[0] < MERGE_THRESHOLD:
                        score, g = best
                        closest = max((x for x in groups[g] if x.vector is not None), key=lambda x: float(x.vector @ m.vector))
                        reviews.append(ReviewPair(0, kind, item_id, m.wording, closest.item_id, closest.wording, score))
                by_key[key] = m
                if m.group_id is not None:
                    groups[m.group_id].append(m)
            grown = [g for g, ms in groups.items() if g > 0 and before.get(g, 0) < THING_MIN_PAPERS <= _papers(ms)
                     and not exact_only(kind, ms[0].wording)][:kind_of_left]
            kind_of_left -= len(grown)
            broader += self._broader(kind, groups, grown, texts)

        new: Dict[int, List[Mention]] = defaultdict(list)
        for m in mentions:
            if m.group_id is not None and m.group_id < 0:
                new[m.group_id].append(m)
                m.group_id = None
        self.store.replace_mentions(item_id, mentions, kinds=kinds)
        written: Dict[int, int] = {}
        for handle, ms in new.items():  # back to back, so a prune between them cannot drop the empty group
            written[handle] = self.store.new_group(ms[0].kind)
            self.store.assign_groups({(m.item_id, m.kind, m.wording): written[handle] for m in ms})
        self.store.add_review(reviews)
        for g, b in broader:
            self.store.set_broader(written.get(g, g), written.get(b, b))
        self.store.prune_groups()
        return answered

    @staticmethod
    def _split(group: List[Mention], wording: str, cannot: Dict[Key, Set[Key]]) -> bool:
        """The reader keeps two of the group's mentions with this wording apart, so the wording alone no longer places a new one."""
        keys = {_key(x) for x in group if x.wording == wording}
        return any(cannot.get(k, set()) & keys for k in keys)

    @staticmethod
    def _nearest(v: np.ndarray, near: List[Mention], vectors: np.ndarray, groups: Dict[int, List[Mention]],
                 bad: Set[Optional[int]]) -> Optional[Tuple[float, int]]:
        """The best average similarity to the groups of the nearest mentions, and that group."""
        top = np.argsort(-(vectors @ v))[:NEIGHBOURS]
        best = None
        for g in {near[i].group_id for i in top} - bad - {None}:
            vs = [x.vector for x in groups[g] if x.vector is not None]
            score = float(np.sum(vs, axis=0) @ v) / len(vs)
            if best is None or score > best[0]:
                best = (score, g)
        return best

    # -- every paper -------------------------------------------------------

    def regroup(self) -> None:
        """Group every mention again, kind by kind, following the reader's corrections."""
        with self._regroup:
            self.error = ""
            self._stop.clear()
            try:
                self._regroup_all()
            except Stopped:
                pass
            finally:
                self._stop.clear()

    def start_regroup(self) -> bool:
        """regroup in the background; False when one is running."""
        if not self._regroup.acquire(blocking=False):
            return False
        self.error = ""
        self._stop.clear()

        def run() -> None:
            try:
                self._regroup_all()
            except Stopped:
                pass  # the reader's own stop is no problem to report
            except Exception as e:  # a pause lands here too, with no message
                logger.exception("Regrouping things failed")
                self.error = str(e) or "Regrouping stopped before it finished."
            finally:
                self._stop.clear()  # before the lock goes, so a stop for this run cannot stop the next
                self._regroup.release()

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        return True

    def _regroup_all(self) -> None:
        must, cannot, hidden = _links(self._rows())
        texts: Dict[str, str] = {}
        for kind in kinds_for(self.look_for):  # a group turned off keeps its mentions, groups and review pairs
            if self._stop.is_set():
                raise Stopped()
            with self._lock:  # per kind, so a paper can be built (or paused) between two kinds
                ms = [m for m in self.store.mentions(kinds=[kind]) if _key(m) not in hidden]
                if not ms:
                    continue
                index = {_key(m): i for i, m in enumerate(ms)}

                def pairs(links: Dict[Key, Set[Key]]) -> List[Tuple[int, int]]:
                    return [(i, index[k]) for i, m in enumerate(ms) for k in links.get(_key(m), ()) if k in index]

                dim = next((len(m.vector) for m in ms if m.vector is not None), 1)
                vectors = np.stack([m.vector if m.vector is not None else np.zeros(dim) for m in ms])
                exact = [exact_only(kind, m.wording) or m.vector is None for m in ms]
                found, near = cluster(vectors, [m.wording for m in ms], pairs(must), pairs(cannot), exact)
                final = [part for members in found for part in self._confirmed(kind, [ms[i] for i in members], must, texts)]
                targets = [g for g, group in enumerate(final)
                           if _papers(group) >= THING_MIN_PAPERS and not exact_only(kind, group[0].wording)]
                broader = self._broader(kind, dict(enumerate(final)), targets, texts)
                if self._stop.is_set():
                    raise Stopped()
                # cluster keeps apart groups a correction separates, so no near pair is one the reader answered
                self.store.replace_kind_groups(kind, final, broader, [
                    ReviewPair(0, kind, ms[i].item_id, ms[i].wording, ms[j].item_id, ms[j].wording, s) for i, j, s in near])
        with self._lock:
            self.store.prune_groups()

    def _confirmed(self, kind: str, group: List[Mention], must: Dict[Key, Set[Key]],
                   texts: Dict[str, str]) -> List[List[Mention]]:
        """The group checked with Same thing: wordings the model does not confirm leave, each as its own group."""
        if len({m.wording for m in group}) < 2:
            return [group]
        mean = _mean(group)
        with_vector = [m for m in group if m.vector is not None]
        anchor = max(with_vector, key=lambda m: float(m.vector @ mean)) if with_vector else group[0]

        def closeness(m: Mention) -> float:
            return float(m.vector @ anchor.vector) if m.vector is not None and anchor.vector is not None else -1.0

        reps: Dict[str, Mention] = {}
        for m in sorted(group, key=closeness, reverse=True):
            if m.wording != anchor.wording:
                reps.setdefault(m.wording, m)
        others = list(reps.values())
        rejected: Set[str] = set()
        for lo in range(0, len(others), SAME_SET - 1):
            part = others[lo:lo + SAME_SET - 1]
            shown = self._shown([anchor] + part, texts)
            result = self._ask(jobs.SAME_THING, jobs.same_thing_input(kind, shown[0], shown[1:]))
            if result.source == "model":  # a stand-in answer never removes anyone
                rejected |= {m.wording for n, m in enumerate(part, 1) if n not in result.value}
        keys = {_key(m) for m in group}
        held = {_key(m) for m in group if must.get(_key(m), set()) & keys}
        leaving: Dict[str, List[Mention]] = defaultdict(list)
        for m in group:
            if m.wording in rejected and _key(m) not in held:
                leaving[m.wording].append(m)
        return [[m for m in group if m.wording not in leaving or _key(m) in held], *leaving.values()]



# ---------------------------------------------------------------------- #
# The read side: things as the reader sees them                          #
# ---------------------------------------------------------------------- #


@dataclass
class Thing:
    id: str
    kind: str
    name: str
    members: List[Mention]  # in the store's order: kind, paper, wording
    papers: List[str]
    named_by: Optional[str]  # the wording the name was taken from; None when the reader renamed it


@dataclass
class ThingView:
    """Every thing of the kinds being looked for, with the reader's corrections laid over the model's groups."""
    things: Dict[str, Thing] = field(default_factory=dict)
    of: Dict[Key, str] = field(default_factory=dict)  # a mention's key -> the thing it belongs to
    mine: Dict[str, List[Mention]] = field(default_factory=dict)  # a paper's mentions, set-aside ones left out
    first: Dict[str, Dict[str, Mention]] = field(default_factory=dict)  # paper -> thing -> its first mention of it
    broader: Dict[str, Set[str]] = field(default_factory=dict)
    narrower: Dict[str, Set[str]] = field(default_factory=dict)
    hidden_mentions: Set[Tuple[str, str, str, str, str]] = field(default_factory=set)

    def chips(self, item_id: str) -> List[Dict[str, Any]]:
        out = [{"id": t.id, "kind": t.kind, "name": t.name, "papers": len(t.papers)}
               for t in (self.things[i] for i in self.first.get(item_id, {}))]
        return sorted(out, key=lambda c: (-c["papers"], c["name"], c["id"]))

    def shared(self, a_id: str, b_id: str) -> List[Tuple[Thing, Mention, Mention]]:
        mine, theirs = self.first.get(a_id, {}), self.first.get(b_id, {})
        return [(self.things[t], mine[t], theirs[t]) for t in sorted(mine.keys() & theirs.keys())]


def common_surface(ms: List[Mention]) -> str:
    """The most common surface; ties go to the shorter, then the alphabetical."""
    count = Counter(m.surface or m.wording for m in ms)
    return min(count, key=lambda s: (-count[s], len(s), s))


class Things:
    """The reader's view of shared things. Nothing a model wrote is here: names and wordings are quoted from the papers."""

    def __init__(self, chroma, store: GraphStore):
        self.chroma, self.store = chroma, store
        self.look_for: Dict[str, bool] = dict(DEFAULT_LOOK_FOR)

    def view(self, corrections=None) -> ThingView:
        # shortcut: reads every mention of the enabled kinds per request, fine to about 50k mentions; cache the view per corrections version when that is slow
        newest_first = corrections.all() if corrections is not None else []
        rows = list(reversed(newest_first))  # effective_groups wants the oldest first
        kinds = kinds_for(self.look_for)
        _, _, set_aside = _links(rows)
        kept = [m for m in (self.store.mentions(kinds=kinds, vectors=False) if kinds else []) if _key(m) not in set_aside]
        # a mention the build has not placed yet is no thing, chip or reason
        placed = [m for m in kept if m.group_id is not None]
        ids = effective_groups([(m.item_key, m.kind, m.wording, m.group_id) for m in placed], rows)
        members: Dict[str, List[Mention]] = defaultdict(list)
        for m in placed:
            members[ids[_key(m)]].append(m)

        renamed: Dict[Key, Tuple[int, str]] = {}
        for rank, row in enumerate(newest_first):
            try:
                if row.get("kind") == "rename":
                    mention = row["mention"]
                    renamed.setdefault((mention["item_key"], mention["kind"], mention["wording"]), (rank, row["name"]))
            except (KeyError, TypeError, AttributeError):
                continue

        view = ThingView(hidden_mentions=corrections.hidden_mentions() if corrections is not None else set())
        by_group: Dict[int, Set[str]] = defaultdict(set)
        for tid, ms in members.items():
            papers = sorted({m.item_id for m in ms})
            if len(papers) < THING_MIN_PAPERS:
                continue
            rename = min((renamed[_key(m)] for m in ms if _key(m) in renamed), default=None)
            surface = common_surface(ms)
            named_by = None if rename else next(m.wording for m in ms if (m.surface or m.wording) == surface)
            view.things[tid] = Thing(tid, ms[0].kind, rename[1] if rename else surface, ms, papers, named_by)
            for m in ms:
                view.of[_key(m)] = tid
                view.first.setdefault(m.item_id, {}).setdefault(tid, m)
                by_group[m.group_id].add(tid)
        for m in kept:
            view.mine.setdefault(m.item_id, []).append(m)

        edges = {(n, b) for g, wider in self.store.broader_links().items()
                 for n in by_group.get(g, ()) for b in by_group.get(wider, ()) if n != b}
        for row in rows:
            try:
                if row.get("kind") == "kind_of":
                    side = [{view.of[t] for t in ((r["item_key"], r["kind"], r["wording"]) for r in row[s]) if t in view.of}
                            for s in ("a", "b")]
                    edges |= {(n, b) for n in side[0] for b in side[1] if n != b}
            except (KeyError, TypeError, AttributeError):
                continue
        for narrow, wide in edges:
            view.broader.setdefault(narrow, set()).add(wide)
            view.narrower.setdefault(wide, set()).add(narrow)
        return view

from backend.graph import jobs  # noqa: E402  last: jobs imports this module's rules
