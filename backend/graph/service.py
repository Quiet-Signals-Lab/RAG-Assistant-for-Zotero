"""Connected papers, maps and single links, read from what the build stored."""
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from backend.graph.aspects import aspect_of_pair
from backend.graph.attributes import attribute_links, author_name, shared_attributes
from backend.graph.corrections import Corrections
from backend.graph.maps import Maps
from backend.graph.jobs import THING_KINDS
from backend.graph.store import GraphStore, ItemFacts, Link, Mention
from backend.graph.works import shared_works
from backend.graph.things import REVIEW_PAGE, Things, ThingView, _key, common_surface, parse_thing_id
from backend.vector_db import ChromaClient

MAP_LIMIT = 60
MAX_ATTRIBUTE_SPREAD = 30
GROUP_ORDER = ("cites",) + THING_KINDS + ("works", "similar", "tag", "collection", "related", "author")
# Shared cited works are not followed: of 87 connected papers they added to Search, 2 were relevant, and chat gold_hit did not move (2026-12-14).
LINKED_KINDS = ("cites",) + THING_KINDS  # what a search follows outward from its results
ANSWERS = ("same", "different", "kind_of")

# a reason as it is held inside: the passages are still ids
_Reason = Dict[str, Any]


def _paper(f: ItemFacts) -> Dict[str, Any]:
    return {"item_id": f.item_id, "item_key": f.item_key, "group_id": f.group_id, "title": f.title,
            "year": f.year, "authors": [author_name(a) for a in f.authors]}


def _short(f: ItemFacts) -> str:
    """The paper as the reader's window names it: surname(s) and year."""
    names = [a[0] for a in f.authors]
    who = (f.title or "Untitled") if not names else " & ".join(names) if len(names) < 3 else f"{names[0]} et al."
    return f"{who} ({f.year if f.year is not None else 'n.d.'})"


THING_REFS_MAX = 500


def _ref(m: Mention) -> Dict[str, str]:
    return {"item_key": m.item_key, "kind": m.kind, "wording": m.wording}


def _passage(found: Dict[str, tuple], chunk_id: str, mark: Optional[List[int]] = None) -> Optional[Dict[str, Any]]:
    if chunk_id not in found:
        return None
    text, meta = found[chunk_id]
    return {"id": chunk_id, "text": text, "page": meta.get("page"), "section": meta.get("section"),
            **({"mark": mark} if mark else {})}


def _mark(m: Mention) -> Optional[List[int]]:
    return [m.start, m.end] if m.end > m.start else None


def _best(reasons: List[_Reason]) -> float:
    return max(r["score"] for r in reasons)


class GraphService:
    def __init__(self, chroma: ChromaClient, store: GraphStore, corrections: Optional[Corrections] = None,
                 maps: Optional[Maps] = None):
        self.chroma = chroma
        self.store = store
        self.corrections = corrections
        self.maps = maps
        self.things: Optional[Things] = None  # set by wire_graph

    # -- what the reasons between papers are ----------------------------------

    def _view(self) -> ThingView:
        return self.things.view(self.corrections) if self.things else ThingView()

    def _context(self) -> Tuple[Dict[str, ItemFacts], FrozenSet[Tuple[str, str]], Set[Tuple[str, str, str]], ThingView]:
        # shortcut: reads every paper's facts per request, fine to about 20k papers; index tag and author membership when that is slow
        facts = self.store.facts()
        skip = frozenset((g["kind"], g["name"]) for g in shared_attributes(facts)
                         if len(g["item_ids"]) > MAX_ATTRIBUTE_SPREAD)
        hidden = self.corrections.hidden() if self.corrections else set()
        return facts, skip, hidden, self._view()

    @staticmethod
    def _reasons(a: ItemFacts, b: ItemFacts, stored: List[Link], skip, hidden, view: ThingView,
                 kinds: Optional[List[str]], works: Sequence[str] = ()) -> List[_Reason]:
        """Why a and b are connected, seen from a. `stored` holds the links between them in either direction;
        `works` the titles of the works they both cite, when that is two or more."""
        seen, out = set(), []
        for l in stored + attribute_links(a, b, skip):
            if (kinds is not None and l.kind not in kinds) or (*sorted((a.item_key, b.item_key)), l.kind) in hidden:
                continue
            mine, theirs = (l.a_chunk, l.b_chunk) if l.a == a.item_id else (l.b_chunk, l.a_chunk)
            key = (l.kind, l.detail, frozenset((mine, theirs)))  # a similar link is stored from both sides
            if key in seen:
                continue
            seen.add(key)
            direction = ("out" if l.a == a.item_id else "in") if l.kind == "cites" else None
            out.append({"kind": l.kind, "direction": direction, "detail": l.detail, "score": l.score,
                        "a_chunk": mine or None, "b_chunk": theirs or None})
        for thing, mine, theirs in view.shared(a.item_id, b.item_id):
            (ka, wa), (kb, wb) = sorted([(a.item_key, mine.wording), (b.item_key, theirs.wording)])
            if ((kinds is not None and thing.kind not in kinds) or len(thing.papers) > MAX_ATTRIBUTE_SPREAD
                    or (*sorted((a.item_key, b.item_key)), thing.kind) in hidden
                    or (ka, kb, thing.kind, wa, wb) in view.hidden_mentions):
                continue
            out.append({"kind": thing.kind, "direction": None, "detail": thing.name, "score": 0.0,
                        "a_chunk": mine.chunk_id or None, "b_chunk": theirs.chunk_id or None,
                        "a_mark": _mark(mine), "b_mark": _mark(theirs), "thing_id": thing.id,
                        "a_wording": mine.wording, "b_wording": theirs.wording})
        if works and (kinds is None or "works" in kinds) and (*sorted((a.item_key, b.item_key)), "works") not in hidden:
            out += [{"kind": "works", "direction": None, "detail": w, "score": 0.0, "a_chunk": None, "b_chunk": None}
                    for w in works]
        return sorted(out, key=lambda r: (GROUP_ORDER.index(r["kind"]), -r["score"]))

    def _connected(self, item_id: str, ctx, kinds: Optional[List[str]] = None) -> Dict[str, List[_Reason]]:
        facts, skip, hidden, view = ctx
        me = facts[item_id]
        stored: Dict[str, List[Link]] = {}
        for l in self.store.links_for(item_id):
            stored.setdefault(l.b if l.a == item_id else l.a, []).append(l)
        cited = shared_works(self.store, item_id) if kinds is None or "works" in kinds else {}
        found = {}
        for other_id, other in facts.items():
            if other_id != item_id:
                reasons = self._reasons(me, other, stored.get(other_id, []), skip, hidden, view, kinds, cited.get(other_id, ()))
                if reasons:
                    found[other_id] = reasons
        return found

    def linked(self, item_ids: List[str], exclude=()) -> Dict[str, Dict[str, int]]:
        """Papers linked to `item_ids` by citation or a shared thing, the most-linked first.

        Per paper: how many of `item_ids` cite it, how many it cites, and how many share a
        method, dataset or source with it. Similar passages and the reader's own tags and
        collections are left out: a search already ranks by similarity, and a tag is not evidence.
        """
        ctx = self._context()
        facts = ctx[0]
        left_out = set(exclude) | set(item_ids)
        found: Dict[str, Dict[str, int]] = {}
        for seed in item_ids:
            if seed not in facts:
                continue
            for other, reasons in self._connected(seed, ctx, kinds=list(LINKED_KINDS)).items():
                if other in left_out:
                    continue
                counts = found.setdefault(other, {"cited_by": 0, "cites": 0, "shared": 0, "of": 0})
                counts["of"] += 1
                counts["cited_by"] += any(r["direction"] == "out" for r in reasons)
                counts["cites"] += any(r["direction"] == "in" for r in reasons)
                counts["shared"] += any(r["kind"] != "cites" for r in reasons)
        # A paper most of the library cites (48 of 999 cite "Language Models are Few-Shot Learners") says
        # little about one result that cites it too; linked to two of them, it does.
        found = {other: c for other, c in found.items() if c["of"] > 1 or c["shared"]
                 or len(self.store.links_for(other, ["cites"])) <= MAX_ATTRIBUTE_SPREAD}
        return dict(sorted(found.items(), key=lambda kv: (-kv[1]["of"], -kv[1]["cited_by"], kv[0])))

    def citing_passages(self, item_ids: List[str], per_item: int = 8) -> List[str]:
        """Ids of the passages in which another paper of the library cites one of `item_ids`: the place where it
        speaks of that paper, which a search on other words does not find. At most `per_item` for each, in the
        order the links are stored; links the reader marked "not connected" are left out, as everywhere else."""
        ctx = self._context()
        facts = ctx[0]
        out: List[str] = []
        for seed in item_ids:
            if seed not in facts:
                continue
            taken = [r["b_chunk"] for reasons in self._connected(seed, ctx, kinds=["cites"]).values()
                     for r in reasons if r["kind"] == "cites" and r["direction"] == "in" and r["b_chunk"]]
            out += taken[:per_item]
        return list(dict.fromkeys(out))

    def _with_aspects(self, reasons: List[_Reason]) -> List[_Reason]:
        """Each similar reason gets the aspect both its passages share, or None; one read of the store."""
        similar = [r for r in reasons if r["kind"] == "similar"]
        labels = self.store.aspects(c for r in similar for c in (r["a_chunk"], r["b_chunk"]) if c)
        return [{**r, "aspect": aspect_of_pair(labels, r["a_chunk"] or "", r["b_chunk"] or "")} if r["kind"] == "similar" else r
                for r in reasons]

    def _passages(self, reasons: List[_Reason]) -> List[Dict[str, Any]]:
        """The reasons with their passage ids turned into passages, in one read of the index."""
        reasons = self._with_aspects(reasons)
        ids = list(dict.fromkeys(r[s] for r in reasons for s in ("a_chunk", "b_chunk") if r[s]))
        found = self.chroma._hydrate(ids)

        return [{**r, "a": _passage(found, r["a_chunk"], r.get("a_mark")), "b": _passage(found, r["b_chunk"], r.get("b_mark"))}
                for r in reasons]

    @staticmethod
    def _plain(reason: Dict[str, Any]) -> Dict[str, Any]:
        return {k: reason[k] for k in ("kind", "direction", "detail", "score", "a", "b", "aspect", "thing_id", "a_wording", "b_wording") if k in reason}

    # -- the three reads --------------------------------------------------------

    def for_item(self, item_id: str) -> Dict[str, Any]:
        ctx = self._context()
        facts, view = ctx[0], ctx[3]
        if item_id not in facts:
            raise KeyError(item_id)
        connected = self._connected(item_id, ctx)
        flat = [(other, r) for other, rs in connected.items() for r in rs]
        full = self._passages([r for _, r in flat])
        by_kind: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        for (other, _), r in zip(flat, full):
            by_kind.setdefault(r["kind"], {}).setdefault(other, []).append(self._plain(r))
        groups = []
        for kind in GROUP_ORDER:
            rows = [{"paper": _paper(facts[o]), "reasons": rs} for o, rs in by_kind.get(kind, {}).items()]
            if rows:
                rows.sort(key=lambda row: (-max(r["score"] for r in row["reasons"]), row["paper"]["title"]))
                groups.append({"kind": kind, "rows": rows})
        return {"item": _paper(facts[item_id]), "groups": groups, "things": view.chips(item_id)}

    def link(self, a_id: str, b_id: str) -> Dict[str, Any]:
        facts, skip, hidden, view = self._context()
        if a_id not in facts or b_id not in facts:
            raise KeyError(a_id if a_id not in facts else b_id)
        stored = [l for l in self.store.links_for(a_id) if b_id in (l.a, l.b)]
        reasons = self._reasons(facts[a_id], facts[b_id], stored, skip, hidden, view, None, shared_works(self.store, a_id).get(b_id, ()))
        return {"a": _paper(facts[a_id]), "b": _paper(facts[b_id]),
                "reasons": [self._plain(r) for r in self._passages(reasons)]}

    def map(self, item_ids: List[str], kinds: Optional[List[str]] = None, year_from: Optional[int] = None,
            year_to: Optional[int] = None, collection: Optional[str] = None, expand: Optional[str] = None,
            limit: int = MAP_LIMIT) -> Dict[str, Any]:
        ctx = self._context()
        facts, skip, hidden, view = ctx
        seeds = list(dict.fromkeys(item_ids))
        alone = len(seeds) == 1
        # A list of papers may name one that left the index or that the build has not read: it is left out and counted.
        known = [i for i in seeds if i in facts]
        if not known or (expand and expand not in facts):
            raise KeyError(next((i for i in seeds + [expand or ""] if i not in facts)))
        missing, seeds = len(seeds) - len(known), known
        limit = max(1, min(limit, MAP_LIMIT))
        if kinds is None:  # papers that cite the same works are left out of a map unless it asks for them
            kinds = [k for k in GROUP_ORDER if k != "works"]

        def wanted(f: ItemFacts) -> bool:
            if (year_from is not None or year_to is not None) and f.year is None:
                return False
            return ((year_from is None or f.year >= year_from) and (year_to is None or f.year <= year_to)
                    and (collection is None or collection in f.collections))

        def around(item_id: str) -> List[str]:
            found = self._connected(item_id, ctx, kinds)
            return sorted((o for o in found if wanted(facts[o])),
                          key=lambda o: (-len({r["kind"] for r in found[o]}), -_best(found[o]), o))

        order = list(seeds)
        if alone:
            order += around(seeds[0])
        if expand:
            order += around(expand)
        order = list(dict.fromkeys(order))
        shown = order[:limit]

        stored: Dict[FrozenSet[str], List[Link]] = {}
        for l in self.store.links_among(shown):
            stored.setdefault(frozenset((l.a, l.b)), []).append(l)
        links = []
        cited = {i: shared_works(self.store, i) for i in shown} if "works" in kinds else {}
        for i, a in enumerate(shown):
            for b in shown[i + 1:]:
                reasons = self._reasons(facts[a], facts[b], stored.get(frozenset((a, b)), []), skip, hidden, view, kinds,
                                        cited.get(a, {}).get(b, ()))
                if reasons:
                    links.append({"a": a, "b": b, "reasons": reasons})
        labelled = iter(self._with_aspects([r for l in links for r in l["reasons"]]))  # same order back
        for l in links:
            l["reasons"] = [{k: r[k] for k in ("kind", "direction", "detail", "score", "a_chunk", "b_chunk", "aspect",
                                                  "thing_id", "a_wording", "b_wording") if k in r}
                            for r in (next(labelled) for _ in l["reasons"])]

        papers = []
        for item_id in shown:
            f = facts[item_id]
            attributes = {("tag", t) for t in f.tags} | {("collection", c) for c in f.collections} \
                | {("author", author_name(a)) for a in f.authors} \
                | {(view.things[t].kind, view.things[t].name) for t in view.first.get(item_id, {})}
            papers.append({**_paper(f), "seed": item_id in seeds,
                           "attributes": [{"kind": k, "name": n} for k, n in sorted(attributes)]})
        on: Dict[str, List[str]] = {}
        for item_id in shown:
            for t in view.first.get(item_id, {}):
                on.setdefault(t, []).append(item_id)
        things = [{"kind": view.things[t].kind, "name": view.things[t].name, "item_ids": ids}  # no spread cap: a colour tag, not a link
                  for t, ids in on.items() if len(ids) > 1]
        shared = sorted(shared_attributes({i: facts[i] for i in shown}) + things, key=lambda g: (g["kind"], g["name"]))
        return {"papers": papers, "links": links, "shared": shared,
                "total": len(order), "limit": limit, "missing": missing}

    # -- things -----------------------------------------------------------------

    def thing(self, thing_id: str) -> Dict[str, Any]:
        view = self._view()
        key = parse_thing_id(thing_id)
        if key is None or key not in view.of:
            raise KeyError(thing_id)
        t = view.things[view.of[key]]
        facts = self.store.facts(t.papers)
        firsts = [view.first[i][t.id] for i in t.papers]
        found = self.chroma._hydrate(list(dict.fromkeys(m.chunk_id for m in firsts if m.chunk_id)))
        by_wording: Dict[str, List[Mention]] = {}
        for m in t.members:
            by_wording.setdefault(m.wording, []).append(m)
        def refs(ms: List[Mention]) -> List[Dict[str, str]]:
            # every member, not one per paper: a split moves them all; capped so a page stays small, with the full count beside so a cut is never silent
            return sorted((_ref(m) for m in ms), key=lambda r: (r["item_key"], r["wording"]))[:THING_REFS_MAX]

        wordings = sorted(({"wording": w, "surface": common_surface(ms), "papers": len({m.item_id for m in ms}), "count": len(ms), "refs": refs(ms)}
                           for w, ms in by_wording.items() if w != t.named_by), key=lambda x: (-x["papers"], x["wording"]))
        rows = [{"paper": _paper(facts[m.item_id]), "role": m.role, "surface": m.surface, "mention": _ref(m),
                 "passage": _passage(found, m.chunk_id, _mark(m))}
                for m in firsts if m.item_id in facts]
        rows.sort(key=lambda r: (r["paper"]["year"] is None, r["paper"]["year"] or 0, r["paper"]["title"]))

        def named(ids):
            return sorted(({"id": i, "name": view.things[i].name} for i in ids), key=lambda x: (x["name"], x["id"]))

        others = sorted(({"id": o.id, "name": o.name, "papers": len(o.papers)} for o in view.things.values()
                         if o.kind == t.kind and o.id != t.id), key=lambda x: (-x["papers"], x["name"], x["id"]))
        return {"id": t.id, "kind": t.kind, "name": t.name, "wordings": wordings,
                "broader": named(view.broader.get(t.id, ())), "narrower": named(view.narrower.get(t.id, ())),
                "named_count": len(by_wording.get(t.named_by, [])), "named_refs": refs(by_wording.get(t.named_by, [])), "papers": rows, "others": others}

    def review(self) -> Dict[str, Any]:
        """Pairs of mentions the build could not settle, as two quoted passages each and no score."""
        view = self._view()
        # only mentions the reader can see: a kind turned off in Look for, or a mention set aside, is not in the view
        found = {(m.item_id, m.kind, m.wording): m for ms in view.mine.values() for m in ms}
        answered = []
        for row in self.corrections.all() if self.corrections else []:
            try:
                if row.get("kind") in ANSWERS:
                    answered.append([{(r["item_key"], r["kind"], r["wording"]) for r in row[s]} for s in ("a", "b")])
            except (KeyError, TypeError, AttributeError):
                continue
        left = []
        for p in self.store.review_pairs():
            a, b = found.get((p.a_item, p.kind, p.a_wording)), found.get((p.b_item, p.kind, p.b_wording))
            if a is None or b is None:
                continue
            ka, kb = _key(a), _key(b)
            if not any((ka in x and kb in y) or (kb in x and ka in y) for x, y in answered):
                left.append((p, a, b))
        shown = left[:REVIEW_PAGE]
        facts = self.store.facts({m.item_id for _, a, b in shown for m in (a, b)})
        passages = self.chroma._hydrate(list(dict.fromkeys(m.chunk_id for _, a, b in shown for m in (a, b) if m.chunk_id)))

        def side(m: Mention) -> Dict[str, Any]:
            return {"paper": _paper(facts[m.item_id]), "passage": _passage(passages, m.chunk_id, _mark(m)),
                    "surface": m.surface, "mention": _ref(m)}

        return {"count": len(left), "items": [{"id": p.review_id, "kind": p.kind, "a": side(a), "b": side(b)}
                                              for p, a, b in shown if a.item_id in facts and b.item_id in facts]}

    def answer_review(self, review_id: int, answer: str) -> Dict[str, Any]:
        if answer not in ANSWERS:
            raise ValueError(f"answer must be one of {', '.join(ANSWERS)}")
        pair = next((p for p in self.store.review_pairs() if p.review_id == review_id), None)
        if pair is None:
            raise KeyError(review_id)
        both = {(m.item_id, m.wording): m for m in self.store.mentions(kinds=[pair.kind], item_ids=[pair.a_item, pair.b_item], vectors=False)}
        a, b = both.get((pair.a_item, pair.a_wording)), both.get((pair.b_item, pair.b_wording))
        facts = self.store.facts([pair.a_item, pair.b_item])
        if a is None or b is None or a.item_id not in facts or b.item_id not in facts:
            self.store.take_review(review_id)  # the paper or mention it asked about is gone
            raise KeyError(review_id)
        row = self.corrections.add(answer, {"a": [_ref(a)], "b": [_ref(b)],
                                            "a_label": f"{a.surface} in {_short(facts[a.item_id])}",
                                            "b_label": f"{b.surface} in {_short(facts[b.item_id])}"})
        self.store.take_review(review_id)  # after the correction is saved, so a failed save keeps the pair
        return row

    def thing_cells(self, item_ids: List[str], kinds: List[str]) -> Dict[str, Dict[str, Optional[Dict[str, Any]]]]:
        """Per paper and thing kind: the passage of its first mention and the things its mentions belong to.
        A cell is None for a paper whose things have not been worked out yet."""
        view = self._view()
        waiting = set(self.store.pending("things", item_ids))
        things: Dict[Tuple[str, str], List[Dict[str, str]]] = {}
        first: Dict[Tuple[str, str], Optional[Mention]] = {}
        for i in item_ids:
            for k in kinds:
                ids = {view.of[_key(x)] for x in view.mine.get(i, []) if x.kind == k and _key(x) in view.of}
                things[(i, k)] = sorted(({"id": t, "name": view.things[t].name} for t in ids), key=lambda x: (x["name"], x["id"]))
                # the passage quotes a chip's own mention, so what the cell shows is what its first chip says
                first[(i, k)] = view.first[i][things[(i, k)][0]["id"]] if things[(i, k)] else \
                    next((m for m in view.mine.get(i, []) if m.kind == k), None)
        found = self.chroma._hydrate(list(dict.fromkeys(m.chunk_id for m in first.values() if m and m.chunk_id)))
        out: Dict[str, Dict[str, Optional[Dict[str, Any]]]] = {}
        for i in item_ids:
            out[i] = {}
            for k in kinds:
                m = first[(i, k)]
                out[i][k] = None if i in waiting else {
                    "passage": _passage(found, m.chunk_id, _mark(m)) if m else None,
                    "things": things[(i, k)], "source": "things"}
        return out
