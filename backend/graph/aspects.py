"""How many labelled links a paper gets, set against a day's work for a thousand papers."""

from typing import Any, Callable, Dict, Iterable, List, Optional

from backend.clerk import Job, Result
from backend.graph.attributes import author_name
from backend.graph.jobs import PASSAGE_ASPECT, PICK_ASPECT_PASSAGE, passage_aspect_input, pick_input
from backend.graph.store import GraphStore
from backend.vector_db import ChromaClient

DAY_SECONDS = 86400
TARGET_PAPERS = 1000
ASPECT_SHARE = 0.5  # half a day, so the build leaves the model free for the rest of the day
COMPARE_CALLS = 4
# shortcut: from ALSO_TRY's 1.96 s median on Qwen3-4B (docs/DESK_CLERK.md); reset from eval_clerk.py's timing of these two jobs
SECONDS_PER_CALL = 2.0
COMPARE_LIMIT = 60
SEARCH_PHRASES = {
    "problem": "the problem or research question this paper addresses",
    "method": "the method or approach this paper uses",
    "data": "the data, corpus or sources this paper studies",
    "finding": "the main finding or result of this paper",
}
ASPECT_LINKS_PER_ITEM = 8  # links_per_item_for(SECONDS_PER_CALL), which a test checks


def links_per_item_for(seconds_per_call: float) -> int:
    # each labelled link costs at most two calls, one per passage
    return max(1, int((ASPECT_SHARE * DAY_SECONDS / seconds_per_call / TARGET_PAPERS - COMPARE_CALLS) / 2))


def day_projection(seconds_per_aspect_call: float, seconds_per_pick_call: float, links_per_item: int = ASPECT_LINKS_PER_ITEM) -> Dict[str, Any]:
    hours = (2 * links_per_item * seconds_per_aspect_call + COMPARE_CALLS * seconds_per_pick_call) * TARGET_PAPERS / 3600
    return {"calls_per_paper": 2 * links_per_item + COMPARE_CALLS, "hours_for_1000": round(hours, 1), "fits": round(hours, 1) <= 24 * ASPECT_SHARE}


class ModelUnavailable(Exception):
    """The model stopped answering; the paper in hand is left unfinished."""


def _to_label(store: GraphStore, item_id: str) -> List[str]:
    """The passages at the ends of the item's best similar links, its own end first, that have no model answer yet.
    A fallback label is a stand-in, so it is asked again."""
    pairs: Dict[frozenset, tuple] = {}
    for l in store.links_for(item_id, kinds=["similar"]):  # best score first
        mine, theirs = (l.a_chunk, l.b_chunk) if l.a == item_id else (l.b_chunk, l.a_chunk)
        if mine and theirs:
            pairs.setdefault(frozenset((mine, theirs)), (mine, theirs))
    ids = list(dict.fromkeys(c for pair in list(pairs.values())[:ASPECT_LINKS_PER_ITEM] for c in pair))
    known = store.aspects(ids, model_only=True)
    return [c for c in ids if c not in known]


def count_unlabelled(store: GraphStore, item_ids: Iterable[str]) -> int:
    return len({c for i in item_ids for c in _to_label(store, i)})


def label_item(item_id: str, *, store: GraphStore, chroma: ChromaClient, ask: Callable[[Job, Dict[str, Any]], Result]) -> bool:
    """False when a passage got only a stand-in (timeout or guard), so the builder asks again on a later run."""
    ids = _to_label(store, item_id)
    found = chroma._hydrate(ids)
    answered = True
    for chunk_id in ids:
        if chunk_id not in found:
            continue
        text, meta = found[chunk_id]
        result = ask(PASSAGE_ASPECT, passage_aspect_input(text, meta.get("section") or ""))
        if result.reason.startswith(("no_model", "provider_error")):
            raise ModelUnavailable(result.reason)
        store.set_aspect(chunk_id, result.value, "model" if result.source == "model" else "fallback")
        answered = answered and result.source == "model"
    return answered


def aspect_of_pair(labels: Dict[str, str], a_chunk: str, b_chunk: str) -> Optional[str]:
    a, b = labels.get(a_chunk), labels.get(b_chunk)
    return a if a and a == b and a != "none" else None


def fill_cells(item_id: str, wanted: List[str], *, store: GraphStore,
               candidates: Callable[[str, str], List[Dict[str, Any]]],
               ask: Callable[[Job, Dict[str, Any]], Result], wait: Callable[[], None]) -> None:
    """Pick the passage of one paper that best answers each wanted aspect; "" when none does."""
    for aspect in wanted:
        wait()
        cands = candidates(item_id, SEARCH_PHRASES[aspect])
        result = ask(PICK_ASPECT_PASSAGE, pick_input(aspect, cands))
        if result.reason.startswith("provider_error"):
            raise ModelUnavailable(result.reason)
        chunk = cands[result.value - 1]["id"] if result.value > 0 else ""
        source = "model" if result.source == "model" else "no_model" if result.reason == "no_model" else "fallback"
        store.set_cell(item_id, aspect, chunk, source)


def compare_rows(item_ids: List[str], columns: List[str], *, store: GraphStore, chroma: ChromaClient,
                 model_ready: bool) -> Dict[str, Any]:
    facts = store.facts(item_ids)
    ids = [i for i in dict.fromkeys(item_ids) if i in facts]
    shown = ids[:COMPARE_LIMIT]
    kept = store.cells(shown)
    found = chroma._hydrate([c for i in shown for c, _ in kept.get(i, {}).values() if c])
    rows: List[Dict[str, Any]] = []
    missing: Dict[str, List[str]] = {}
    for i in shown:
        f, cells = facts[i], {}
        for column in columns:
            row = kept.get(i, {}).get(column)
            if row is None or (row[0] and row[0] not in found):
                cells[column] = None
                continue
            chunk, source = row
            passage = None
            if chunk:
                text, meta = found[chunk]
                passage = {"id": chunk, "text": text, "page": meta.get("page") or None, "section": meta.get("section") or ""}
            cells[column] = {"passage": passage, "source": source}
        todo = [c for c in columns if cells[c] is None or (model_ready and cells[c]["source"] == "no_model")]
        if todo:
            missing[i] = todo
        rows.append({"paper": {"item_id": i, "item_key": f.item_key, "group_id": f.group_id, "title": f.title,
                               "year": f.year, "authors": [author_name(a) for a in f.authors]}, "cells": cells})
    return {"columns": columns, "rows": rows, "total": len(ids), "missing": missing}
