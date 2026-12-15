"""Builds the graph's links in the background: facts, reference text, item vectors, then each
paper's citations (both ways) and similar passages; then the model steps the reader started."""
import copy
import logging
import os
import sqlite3
import threading
import time
from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import requests

from backend import clerk as clerk_module
from backend.chunking import chunk_blocks, reference_text
from backend.clerk import Clerk, Job, ModelGate, Result
from backend.external_api_utils import fetch_citation_chain
from backend.graph import jobs
from backend.graph.answers import AnswerCache
from backend.graph.aspects import ModelUnavailable
from backend.graph.citations import CatalogueEntry, citing_passage, find_citations, norm
from backend.graph.online import clean_doi, online_links
from backend.graph.similar import NEIGHBOURS, best_pairs, mean_vector
from backend.graph.store import GraphStore, ItemFacts, Link
from backend.graph.works import find_works
from backend.pdf import PDF

logger = logging.getLogger(__name__)

ZOTERO_PAGE = 400
# shortcut: one request a second without an API key; Semantic Scholar's terms for bulk lookups are unchecked (spec, Open risks)
ONLINE_PAUSE = 1.0
NO_MODEL = "No language model is set up. Choose one under Language model."
CLOUD_OFF = "Your language model is a cloud service. Turn on “Use my cloud model for this” to use it here."
NOT_ANSWERING = "The model is not answering."
TIMEOUTS_IN_A_ROW = 5


class Paused(Exception):
    """The reader paused while a model step waited for its turn."""


def _split(text: Any) -> List[str]:
    return [t.strip() for t in str(text or "").split(",") if t.strip()]


class GraphBuilder:
    def __init__(self, chroma, store: GraphStore, zlib, clerk: Optional[Clerk] = None,
                 answers: Optional[AnswerCache] = None, gate: Optional[ModelGate] = None):
        self.chroma, self.store, self.zlib = chroma, store, zlib
        # Its own clerk: search flips allow_cloud on the desk's one for deskClerkCloud.
        self.clerk = clerk if clerk is not None else Clerk(None)
        self.answers, self.gate = answers, gate  # gate None: clerk_module.FOREGROUND, looked up at call time
        self.model_steps: Dict[str, Callable[[str], Any]] = {}  # a step returning False is asked again on a later run
        self.model_estimates: Dict[str, Callable[[List[str]], Tuple[int, int]]] = {}
        self.cell_step: Optional[Callable[[str, List[str]], None]] = None
        self._focus: Optional[str] = None
        self._wanted: Dict[str, List[str]] = {}  # item -> Compare columns asked for; guarded by _lock
        self._cell: Optional[Tuple[str, List[str]]] = None  # the cells in hand
        self._timing: Dict[str, Tuple[float, int]] = {}  # step -> (seconds, papers) finished in this model run
        self._paused = threading.Event()
        self._lock = threading.Lock()  # guards _thread and _error
        self._thread: Optional[threading.Thread] = None
        self._error: Optional[str] = None
        self._running = False
        self._rerun = False
        self.online = False  # main.py sets it from the reader's choice; nothing is sent while it is False
        self.cloud_consent = False  # main.py sets it from graphCloud; used by starts no request asked for
        self.on_pause: Callable[[], None] = lambda: None  # wire_graph: ends a regroup under way
        self.paused_by_reader = False  # the reader's Pause holds until start(); Compare queues nothing meanwhile
        self._timeouts = 0  # timed-out calls in a row
        self._catalogue: Optional[Dict[str, CatalogueEntry]] = None
        self._passages = lru_cache(maxsize=8)(self._read_passages)
        self._vectors = lru_cache(maxsize=16)(self.chroma.item_vectors)

    # -- steps ------------------------------------------------------------

    def refresh_facts(self) -> None:
        stored = self.store.facts()  # what earlier runs read; a locked Zotero must not erase it
        related: Optional[Dict[str, List[str]]] = None
        try:
            related = self.zlib.get_related_items()
        except sqlite3.OperationalError as e:
            logger.warning("Could not read related items from Zotero: %s", e)
        rows = self.chroma._item_rows()
        bib: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(rows), ZOTERO_PAGE):
            try:
                bib.update(self.zlib.get_bibliographic([r["item_id"] for r in rows[i:i + ZOTERO_PAGE]]))
            except sqlite3.OperationalError as e:
                logger.warning("Could not read citation data from Zotero: %s", e)
        for row in rows:
            item_id, b, old = row["item_id"], bib.get(row["item_id"]), stored.get(row["item_id"])
            if b:
                key, group, doi = b.get("item_key") or "", b.get("group_id"), b.get("doi") or ""
                authors = [(c["last"], (c.get("first") or "")[:1]) for c in b.get("creators", [])
                           if c.get("role") == "author"]
            elif old:  # Zotero unreadable or without the item: keep what was read before
                key, group, doi, authors = old.item_key, old.group_id, old.doi, old.authors
            else:  # never read: the index kept the key and group
                meta = self.chroma.get_item_metadata(item_id) or {}
                key, group, doi, authors = row.get("item_key") or meta.get("item_key") or "", \
                    meta.get("group_id") or None, "", []
            year = row.get("year") if isinstance(row.get("year"), int) and row["year"] > 0 else None  # 0 and -1 mean unknown
            rel = old.related if related is None and old else (related or {}).get(item_id, [])
            self.store.set_facts(ItemFacts(
                item_id, key, group, row.get("title") or "", year, doi,
                _split(row.get("tags")), _split(row.get("collections")), authors, rel))
            # Short titles and DOIs are matched on these, so a paper first built from the index's
            # copy (Zotero locked) must match again once it has read them.
            if old and (old.doi, old.year, old.authors[:1]) != (doi, year, authors[:1]):
                self.store.unmark(item_id, "citations")
        self._catalogue = None

    def backfill_references(self, item_id: str) -> bool:
        """Read a paper's reference list from its PDF. A missing file stays unset so an unplugged
        drive is tried again later; a file that cannot be parsed stores empty text so it is not
        parsed on every start."""
        try:
            path = (self.chroma.get_item_metadata(item_id) or {}).get("pdf_path")
        except Exception as e:
            logger.warning("Could not look up the PDF of item %s: %s", item_id, e)
            return False
        if not (path and os.path.exists(path)):
            return False
        try:
            blocks = PDF(path).extract_blocks()
            facts = self.store.facts([item_id]).get(item_id)
            text = reference_text(chunk_blocks(blocks, facts.title if facts else ""))
        except Exception as e:
            logger.warning("Could not read the reference list of item %s: %s", item_id, e)
            text = ""
        self.store.set_reference_text(item_id, text)
        return True

    def _read_passages(self, item_id: str) -> List[Tuple[str, str]]:
        ids = self.chroma.collection.get(where={"item_id": item_id}, include=[])["ids"]
        ids = sorted(ids, key=lambda i: int(i.rsplit(":", 1)[1]))
        found = self.chroma._hydrate(ids)
        return [(i, found[i][0]) for i in ids if i in found]

    def _entries(self) -> Dict[str, CatalogueEntry]:
        if self._catalogue is None:
            self._catalogue = {
                i: CatalogueEntry(i, f.title, f.doi, f.authors[0][0] if f.authors else "", f.year)
                for i, f in self.store.facts().items()}
        return self._catalogue

    def _cites(self, citer: str, text: str, entries: List[CatalogueEntry]) -> List[Link]:
        by_id = {e.item_id: e for e in entries}
        return [Link(citer, c.cited, "cites", citing_passage(c, by_id[c.cited], self._passages(citer)), detail=c.entry)
                for c in find_citations(text, entries, citer)]

    def build_item(self, item_id: str) -> None:
        facts = self.store.facts([item_id]).get(item_id)
        if facts is None:
            return
        catalogue = self._entries()
        refs = self.store.reference_text(item_id)  # None: the PDF has not been read, so the citations stay pending
        if refs is not None:
            self.store.replace_links(item_id, "cites", self._cites(item_id, refs, list(catalogue.values())))
        # A reindex clears the links that point at this paper, and a paper added later is cited by
        # reference lists that were read before it existed.
        for citer in self.store.items_citing(norm(facts.title), facts.doi):
            if citer != item_id and item_id in catalogue:
                self.store.add_links(self._cites(citer, self.store.reference_text(citer) or "", [catalogue[item_id]]))
        a_ids, a_vectors = self._vectors(item_id)
        similar: List[Link] = []
        for other, _ in self.store.nearest_items(item_id, NEIGHBOURS):
            b_ids, b_vectors = self._vectors(other)
            similar += [Link(item_id, other, "similar", a, b, score)
                        for a, b, score in best_pairs(a_ids, a_vectors, b_ids, b_vectors)]
        self.store.replace_links(item_id, "similar", similar)
        if refs is not None:
            self.store.mark_done(item_id, "citations")
        self.store.mark_done(item_id, "similar")

    def build_works(self) -> None:
        """The works that two or more reference lists cite, from every list stored so far."""
        # shortcut: reads every stored reference list and rewrites the works, about 4 seconds for 1,000 papers; update per paper when that is slow.
        self.store.replace_works(find_works(self.store.reference_texts(), {i: f.title for i, f in self.store.facts().items()}))

    def _lookup_online(self, item_id: str, doi: str) -> bool:
        """Ask Semantic Scholar for a paper's reference list. False when the request failed, so the
        caller stops asking for this run; the paper stays unasked."""
        try:
            chain = fetch_citation_chain(doi=doi)
        except requests.RequestException as e:
            logger.warning("Semantic Scholar lookup failed, leaving the rest for the next run: %s", e)
            return False
        self.store.set_online_references(item_id, [
            {k: r.get(k) for k in ("title", "year", "authors", "doi")} for r in (chain or {}).get("references", [])])
        time.sleep(ONLINE_PAUSE)
        return True

    def _apply_online(self, item_id: str, facts: Dict[str, ItemFacts]) -> None:
        """Add the cached Semantic Scholar list's citations that the PDF's own list did not give.
        Run after build_item, which replaces an item's cites rows."""
        refs = self.store.online_references(item_id)
        if refs:
            have = {(l.a, l.b) for l in self.store.links_for(item_id, kinds=["cites"])}
            self.store.add_links([l for l in online_links(item_id, refs, facts) if (l.a, l.b) not in have])

    # -- running ----------------------------------------------------------

    def run(self) -> None:
        self._passages.cache_clear()
        self._vectors.cache_clear()
        self.refresh_facts()
        ids = list(self.store.facts())
        for item_id in ids:  # cheap, and every paper's similar links need all of them
            if self._paused.is_set():
                return
            if not self.store.has_item_vector(item_id):
                vectors = self.chroma.item_vectors(item_id)[1]
                if len(vectors):
                    self.store.set_item_vector(item_id, mean_vector(vectors))
        # Each paper is built as soon as its PDF is read, so links appear while the rest are still
        # being read. Both directions of a citation are found whichever paper is built first.
        pending = set(self.store.pending("citations", ids)) | set(self.store.pending("similar", ids))
        facts = self.store.facts()
        failed = False

        def ask(item_id: str) -> None:
            nonlocal failed  # self.online is read on every call, so switching it off stops a run under way
            doi = clean_doi(facts[item_id].doi)
            if self.online and doi and not failed and self.store.online_references(item_id) is None:
                failed = not self._lookup_online(item_id, doi)

        for item_id in ids:
            if self._paused.is_set():
                return
            if item_id in pending:
                if self.store.reference_text(item_id) is None:
                    self.backfill_references(item_id)
                self.build_item(item_id)
        # Works recur across papers, so a paper whose list is newly read means one pass over all the lists.
        waiting = set(self.store.pending("citations", ids))
        unread = [i for i in self.store.pending("works", ids) if i not in waiting]
        if unread and not self._paused.is_set():
            self.build_works()
            for item_id in unread:
                self.store.mark_done(item_id, "works")
        # Every paper is asked only after the local build, which the lookups must not slow.
        for item_id in ids:
            if self._paused.is_set():
                break
            ask(item_id)
        # Last, once every PDF link of this run exists, so a citation the PDF list gave is not doubled.
        for item_id in ids:
            self._apply_online(item_id, facts)

    # -- model steps ------------------------------------------------------

    def ask(self, job: Job, data: Dict[str, Any]) -> Result:
        result = jobs.ask(self.clerk, self.answers, job, data, wait=self.wait_turn)
        if result.reason != "kept":  # a kept answer is not a call
            self._timeouts = self._timeouts + 1 if result.reason == "timeout" else 0
            if self._timeouts >= TIMEOUTS_IN_A_ROW:
                raise ModelUnavailable("timeout")
        return result

    def wait_turn(self) -> None:
        gate = self.gate if self.gate is not None else clerk_module.FOREGROUND
        if not gate.wait_quiet(self._paused.is_set):
            raise Paused()

    def focus(self, item_id: str) -> None:
        self._focus = item_id

    def _next_model_item(self, ready: List[str], left: Set[Tuple[str, str]]) -> Optional[Tuple[str, str]]:
        with self._lock:
            if self._wanted:  # a Compare table is open on them: before any step
                item_id = next(iter(self._wanted))
                self._cell = (item_id, self._wanted.pop(item_id))
                return "cells", item_id
        running = [s for s in self.store.running_steps() if s in self.model_steps]
        pending = {s: [i for i in self.store.pending(s, ready) if (s, i) not in left] for s in running}
        for step in running:
            if self._focus in pending[step]:
                return step, self._focus
        for step in running:
            if pending[step]:
                return step, pending[step][0]
        return None

    def run_models(self) -> None:
        """Every pending paper of every running model step, one at a time, the open paper first.
        Stops when paused or when a start() asks for the no-model steps to go round again."""
        ids = list(self.store.facts())
        not_similar = set(self.store.pending("similar", ids))
        ready = [i for i in ids if i not in not_similar]  # a model step needs the paper's similar passages
        left: Set[Tuple[str, str]] = set()  # papers given only stand-in answers, asked again on a later run
        with self._lock:
            self._timing = {}
        self._timeouts = 0
        try:
            while not self._paused.is_set() and not self._rerun:
                nxt = self._next_model_item(ready, left)
                if nxt is None:
                    return
                step, item_id = nxt
                began = time.monotonic()
                try:
                    if step == "cells":
                        try:
                            self.cell_step(*self._cell)
                        finally:
                            with self._lock:
                                self._cell = None
                        continue
                    finished = self.model_steps[step](item_id)
                except Paused:
                    return
                except ModelUnavailable as e:  # running steps are kept, so a restart tries again
                    reason = str(e)
                    problem = NOT_ANSWERING if reason == "timeout" else \
                        self.model_problem(self.clerk.allow_cloud) if reason.startswith("no_model") else ""
                    with self._lock:
                        self._wanted.clear()
                        self._error = problem or f"The language model stopped answering ({reason}). Start again when it is running."
                    return
                if finished is False:
                    left.add(nxt)
                else:
                    self.store.mark_done(item_id, step)
                with self._lock:
                    seconds, papers = self._timing.get(step, (0.0, 0))
                    self._timing[step] = (seconds + time.monotonic() - began, papers + 1)
        finally:
            with self._lock:
                self._timing = {}
                if self._paused.is_set():  # a hold must not leave cells queued for a start() with other settings
                    self._wanted.clear()

    def model_problem(self, cloud: bool) -> str:
        """Empty when a model can be used for the model steps, else what the reader should do."""
        probe = copy.copy(self.clerk)  # its own allow_cloud, so a run under way never sees it flip
        probe.allow_cloud = cloud
        if probe.available():
            return ""
        try:
            provider = self.clerk.provider_manager.get_active_provider()
        except Exception:
            provider = None
        return CLOUD_OFF if not cloud and getattr(provider, "requires_api_key", False) else NO_MODEL

    def estimate(self, steps: List[str]) -> Dict[str, int]:
        unknown = [s for s in steps if s not in self.model_estimates]
        if unknown:
            raise ValueError(f"Unknown step: {', '.join(unknown)}")
        ids = list(self.store.facts())
        passages = calls = 0
        for step in steps:
            p, c = self.model_estimates[step](self.store.pending(step, ids))
            passages, calls = passages + p, calls + c
        return {"passages": passages, "calls": calls}

    # -- thread -----------------------------------------------------------

    def _main(self, models_only: bool = False) -> None:
        while True:
            try:
                if not models_only:
                    self.run()
                models_only = False
                self.run_models()
            except Exception as e:
                logger.exception("Building the graph failed")
                with self._lock:
                    self._error, self._rerun, self._running = str(e), False, False
                    self._wanted.clear()
                return
            with self._lock:  # deciding to stop and clearing _running are one step, so a start() cannot be lost
                again, self._rerun = (self._rerun or bool(self._wanted)) and not self._paused.is_set(), False
                if not again:
                    self._running = False
                    return

    def start(self, steps: Optional[List[str]] = None, cloud: Optional[bool] = None) -> bool:
        """Run in the background: the no-model steps, then the model steps the reader started
        (kept in the store, so they resume after a restart) plus `steps`. Called while a build
        runs, it asks that build to go round again, the steps join it, and it returns False.
        `cloud` None (a start no request asked for, such as after indexing) uses cloud_consent."""
        unknown = [s for s in steps or [] if s not in self.model_steps]
        if unknown:
            raise ValueError(f"Unknown step: {', '.join(unknown)}")
        try:
            if steps:
                self.store.set_running_steps(sorted(set(self.store.running_steps()) | set(steps)))
            self.clerk.allow_cloud = self.cloud_consent if cloud is None else cloud
            with self._lock:
                self.paused_by_reader = False
                self._paused.clear()  # even for a thread still finishing, or the rerun would stop at once
                if self._running:
                    self._rerun = True
                    return False
                self._error = None
                self._running = True
                self._thread = threading.Thread(target=self._main, name="graph-builder", daemon=True)
                self._thread.start()
            return True
        except Exception:
            logger.exception("Could not start the graph builder")
            with self._lock:
                self._running = False
            return False

    def want_cells(self, wanted: Dict[str, List[str]], cloud: Optional[bool] = None) -> None:
        """Queue the Compare cells a table is missing; they are filled before any started step.
        Unlike start(), this runs only the model loop. An item already queued gets the union of columns.
        Nothing is queued while the reader has paused; a run under way keeps its own cloud setting."""
        with self._lock:  # with pause() under the same lock, a Compare poll cannot undo the reader's Pause
            if self.paused_by_reader:
                return
            for item_id, columns in wanted.items():
                if self._cell is not None and self._cell[0] == item_id:  # being filled: the next poll sees them
                    columns = [c for c in columns if c not in self._cell[1]]
                if columns:
                    self._wanted[item_id] = list(dict.fromkeys(self._wanted.get(item_id, []) + columns))
            self._paused.clear()
            if self._running:  # _main looks at the queue before it stops
                return
            self.clerk.allow_cloud = self.cloud_consent if cloud is None else cloud
            self._error = None
            self._running = True
            self._thread = threading.Thread(target=self._main, kwargs={"models_only": True}, name="graph-builder", daemon=True)
            self._thread.start()

    def cells_working(self) -> bool:
        with self._lock:
            return bool(self._wanted) or self._cell is not None

    def wait(self, timeout: Optional[float] = None) -> None:
        with self._lock:
            thread = self._thread if self._running else None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def pause(self) -> None:
        """The reader's pause: the model steps are not resumed after a restart either."""
        with self._lock:
            self.paused_by_reader = True
            self._paused.set()
            self._wanted.clear()
        self.on_pause()
        try:
            self.store.set_running_steps([])
        except sqlite3.Error as e:
            logger.warning("Could not forget the started model steps: %s", e)

    def hold(self) -> None:
        """Stop at the next paper and keep the started steps, for indexing to write meanwhile."""
        self._paused.set()

    def status(self) -> Dict[str, Any]:
        facts = list(self.store.facts().values())
        total = len(facts)
        done = {"references": self.store.count_references(), "citations": self.store.count_done("citations"),
                "similar": self.store.count_done("similar")}
        with self._lock:
            running, error, timing = self._running, self._error, dict(self._timing)
        steps: Dict[str, Any] = {k: {"done": v, "total": total} for k, v in done.items()}
        steps["online"] = {"done": self.store.count_online(), "total": sum(1 for f in facts if clean_doi(f.doi))}
        model = self.clerk.model() if self.model_steps else ""
        for name in self.model_steps:
            finished = self.store.count_done(name)
            seconds, papers = timing.get(name, (0.0, 0))
            eta = round(seconds / papers * max(total - finished, 0)) if papers else None
            steps[name] = {"done": finished, "total": total, "model": model, "eta_seconds": eta}
        return {"running": running, "error": error, "steps": steps, "started": self.store.running_steps()}
