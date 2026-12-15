"""Every read and write of the graph_* tables. They live in the same SQLite file as the
keyword index, so ChromaClient can drop an item's rows when it drops the item."""
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import numpy as np

from backend.graph.citations import norm

VECTOR_PAGE = 2000
IN_LIMIT = 500  # stays under SQLite's bound-variable limit on older builds


@dataclass(frozen=True)
class Link:
    a: str
    b: str
    kind: str
    a_chunk: str = ""
    b_chunk: str = ""
    score: float = 0.0
    detail: str = ""


@dataclass(frozen=True)
class Work:
    """A work cited by two or more papers. `key` is its title with letters and digits only; `owned` is
    the item id of the library paper that is this work, or ''."""
    key: str
    title: str
    owned: str
    item_ids: List[str]


@dataclass
class Mention:
    """One place a paper names a method, dataset, source and so on. Its key is (item_id, kind, wording)."""
    item_id: str
    kind: str
    wording: str
    item_key: str = ""
    surface: str = ""
    chunk_id: str = ""
    start: int = 0
    end: int = 0
    role: str = "mentions"
    vector: Optional[np.ndarray] = None
    group_id: Optional[int] = None


@dataclass(frozen=True)
class ReviewPair:
    review_id: int
    kind: str
    a_item: str
    a_wording: str
    b_item: str
    b_wording: str
    score: float


@dataclass
class ItemFacts:
    item_id: str
    item_key: str = ""
    group_id: Optional[int] = None
    title: str = ""
    year: Optional[int] = None
    doi: str = ""
    tags: List[str] = field(default_factory=list)
    collections: List[str] = field(default_factory=list)
    authors: List[Tuple[str, str]] = field(default_factory=list)  # (surname, first initial)
    related: List[str] = field(default_factory=list)


def create_tables(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS graph_refs (item_id TEXT PRIMARY KEY, text TEXT, norm TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_links (a TEXT NOT NULL, b TEXT NOT NULL, kind TEXT NOT NULL,"
        " a_chunk TEXT NOT NULL DEFAULT '', b_chunk TEXT NOT NULL DEFAULT '', score REAL, detail TEXT,"
        " PRIMARY KEY (a, b, kind, a_chunk, b_chunk))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS graph_links_b ON graph_links(b)")
    conn.execute("CREATE TABLE IF NOT EXISTS graph_vectors (item_id TEXT PRIMARY KEY, vector BLOB NOT NULL)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_items (item_id TEXT PRIMARY KEY, item_key TEXT, group_id INTEGER,"
        " title TEXT, year INTEGER, doi TEXT, tags TEXT, collections TEXT, authors TEXT, related TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_progress (item_id TEXT NOT NULL, step TEXT NOT NULL,"
        " PRIMARY KEY (item_id, step))"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS graph_online (item_id TEXT PRIMARY KEY, refs TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_aspects (chunk_id TEXT PRIMARY KEY, item_id TEXT NOT NULL,"
        " aspect TEXT NOT NULL, source TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_cells (item_id TEXT NOT NULL, aspect TEXT NOT NULL,"
        " chunk_id TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY (item_id, aspect))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_works (work_id INTEGER PRIMARY KEY, key TEXT NOT NULL, title TEXT NOT NULL,"
        " owned TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_work_cites (work_id INTEGER NOT NULL, item_id TEXT NOT NULL,"
        " PRIMARY KEY (work_id, item_id))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS graph_work_cites_item ON graph_work_cites(item_id)")
    conn.execute("CREATE TABLE IF NOT EXISTS graph_run (step TEXT PRIMARY KEY)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_mentions (item_id TEXT NOT NULL, kind TEXT NOT NULL, wording TEXT NOT NULL,"
        " item_key TEXT, surface TEXT, chunk_id TEXT, start INTEGER, end INTEGER, role TEXT, vector BLOB,"
        " group_id INTEGER, PRIMARY KEY (item_id, kind, wording))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS graph_mentions_group ON graph_mentions(kind, group_id)")
    conn.execute("CREATE TABLE IF NOT EXISTS graph_things (group_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, broader INTEGER)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS graph_review (review_id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        " a_item TEXT NOT NULL, a_wording TEXT NOT NULL, b_item TEXT NOT NULL, b_wording TEXT NOT NULL, score REAL)"
    )


def delete_item_rows(conn: sqlite3.Connection, item_id: str) -> None:
    for table in ("graph_refs", "graph_vectors", "graph_items", "graph_progress", "graph_online",
                  "graph_aspects", "graph_cells"):
        conn.execute(f"DELETE FROM {table} WHERE item_id = ?", (item_id,))
    conn.execute("DELETE FROM graph_links WHERE a = ? OR b = ?", (item_id, item_id))
    conn.execute("DELETE FROM graph_work_cites WHERE item_id = ?", (item_id,))
    conn.execute("UPDATE graph_works SET owned = '' WHERE owned = ?", (item_id,))
    conn.execute("DELETE FROM graph_mentions WHERE item_id = ?", (item_id,))
    conn.execute("DELETE FROM graph_review WHERE a_item = ? OR b_item = ?", (item_id, item_id))
    _prune_groups(conn)


def _prune_groups(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM graph_things WHERE group_id NOT IN"
                 " (SELECT group_id FROM graph_mentions WHERE group_id IS NOT NULL)")
    conn.execute("UPDATE graph_things SET broader = NULL WHERE broader IS NOT NULL AND broader NOT IN"
                 " (SELECT group_id FROM graph_things)")


def _unit(vector: np.ndarray) -> np.ndarray:
    v = np.asarray(vector, dtype=np.float64)
    length = np.linalg.norm(v)
    return (v / length if length else v).astype(np.float32)


def _chunks(ids: List[str]) -> Iterator[List[str]]:
    for i in range(0, len(ids), IN_LIMIT):
        yield ids[i:i + IN_LIMIT]


def _link(row: tuple) -> Link:
    return Link(row[0], row[1], row[2], row[3], row[4], row[5] or 0.0, row[6] or "")


_LINK_COLS = "a, b, kind, a_chunk, b_chunk, score, detail"
_LINK_ORDER = " ORDER BY kind, score DESC, a, b"


class GraphStore:
    def __init__(self, path: str):
        self.path = path
        with self._conn() as conn:
            create_tables(conn)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """One short-lived connection per call, as ChromaClient._fts does."""
        conn = sqlite3.connect(self.path)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # -- reference text ---------------------------------------------------

    def set_reference_text(self, item_id: str, text: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO graph_refs(item_id, text, norm) VALUES (?, ?, ?)",
                (item_id, text, norm(text)),
            )

    def reference_text(self, item_id: str) -> Optional[str]:
        with self._conn() as conn:
            row = conn.execute("SELECT text FROM graph_refs WHERE item_id = ?", (item_id,)).fetchone()
        return None if row is None else row[0]

    # shortcut: scans every stored reference list on each call, fine to a few thousand papers; index it when slow.
    def items_citing(self, title_norm: str = "", doi: str = "") -> List[str]:
        found: List[str] = []
        with self._conn() as conn:
            if title_norm:
                found += [r[0] for r in conn.execute(
                    "SELECT item_id FROM graph_refs WHERE instr(' ' || norm || ' ', ' ' || ? || ' ') > 0",
                    (title_norm,))]
            if doi:
                found += [r[0] for r in conn.execute(
                    "SELECT item_id FROM graph_refs WHERE instr(lower(text), ?) > 0", (doi.lower(),))]
        return list(dict.fromkeys(found))

    def reference_texts(self) -> Dict[str, str]:
        with self._conn() as conn:
            return {r[0]: r[1] or "" for r in conn.execute("SELECT item_id, text FROM graph_refs")}

    def count_references(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM graph_refs").fetchone()[0]

    # -- reference lists from Semantic Scholar: [] means asked and nothing found ---

    def set_online_references(self, item_id: str, references: List[Dict[str, Any]]) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO graph_online(item_id, refs) VALUES (?, ?)",
                         (item_id, json.dumps(references)))

    def online_references(self, item_id: str) -> Optional[List[Dict[str, Any]]]:
        with self._conn() as conn:
            row = conn.execute("SELECT refs FROM graph_online WHERE item_id = ?", (item_id,)).fetchone()
        return None if row is None else json.loads(row[0])

    def count_online(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM graph_online").fetchone()[0]

    # -- links ------------------------------------------------------------

    def replace_links(self, item_id: str, kind: str, links: List[Link]) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM graph_links WHERE a = ? AND kind = ?", (item_id, kind))
            self._insert_links(conn, links)

    def add_links(self, links: List[Link]) -> None:
        with self._conn() as conn:
            self._insert_links(conn, links)

    @staticmethod
    def _insert_links(conn: sqlite3.Connection, links: List[Link]) -> None:
        conn.executemany(
            f"INSERT OR REPLACE INTO graph_links({_LINK_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(l.a, l.b, l.kind, l.a_chunk, l.b_chunk, l.score, l.detail) for l in links],
        )

    def links_for(self, item_id: str, kinds: Optional[Iterable[str]] = None) -> List[Link]:
        sql, args = f"SELECT {_LINK_COLS} FROM graph_links WHERE (a = ? OR b = ?)", [item_id, item_id]
        if kinds is not None:
            kinds = list(kinds)
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += kinds
        with self._conn() as conn:
            return [_link(r) for r in conn.execute(sql + _LINK_ORDER, args)]

    def links_among(self, item_ids: Iterable[str]) -> List[Link]:
        ids = list(dict.fromkeys(item_ids))
        wanted = set(ids)
        out: List[Link] = []
        with self._conn() as conn:
            for part in _chunks(ids):
                rows = conn.execute(
                    f"SELECT {_LINK_COLS} FROM graph_links WHERE a IN ({','.join('?' * len(part))})", part)
                out += [_link(r) for r in rows if r[1] in wanted]
        return sorted(out, key=lambda l: (l.kind, -l.score, l.a, l.b))

    # -- works the reference lists cite -----------------------------------

    def replace_works(self, works: List[Work]) -> None:
        """Every work and who cites it, in one transaction: a failure leaves the previous ones."""
        with self._conn() as conn:
            conn.execute("DELETE FROM graph_work_cites")
            conn.execute("DELETE FROM graph_works")
            for w in works:
                work_id = conn.execute("INSERT INTO graph_works(key, title, owned) VALUES (?, ?, ?)",
                                       (w.key, w.title, w.owned)).lastrowid
                conn.executemany("INSERT INTO graph_work_cites(work_id, item_id) VALUES (?, ?)",
                                 [(work_id, i) for i in w.item_ids])

    def work_mates(self, item_id: str, max_citers: int) -> List[Tuple[str, str]]:
        """(other paper, title) for each work `item_id` cites that the other cites too, leaving out
        works cited by more than `max_citers` papers."""
        with self._conn() as conn:
            return conn.execute(
                "SELECT o.item_id, w.title FROM graph_work_cites m JOIN graph_work_cites o ON o.work_id = m.work_id"
                " JOIN graph_works w ON w.work_id = m.work_id WHERE m.item_id = ? AND o.item_id <> m.item_id"
                " AND (SELECT COUNT(*) FROM graph_work_cites c WHERE c.work_id = m.work_id) <= ?"
                " ORDER BY o.item_id, w.title", (item_id, max_citers)).fetchall()

    # -- passage aspects, Compare cells, running steps ---------------------

    def set_aspect(self, chunk_id: str, aspect: str, source: str) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO graph_aspects(chunk_id, item_id, aspect, source) VALUES (?, ?, ?, ?)",
                         (chunk_id, chunk_id.rpartition(":")[0], aspect, source))

    def aspects(self, chunk_ids: Iterable[str], model_only: bool = False) -> Dict[str, str]:
        ids = list(dict.fromkeys(chunk_ids))
        out: Dict[str, str] = {}
        only = " AND source = 'model'" if model_only else ""
        with self._conn() as conn:
            for part in _chunks(ids):
                out.update(conn.execute(
                    f"SELECT chunk_id, aspect FROM graph_aspects WHERE chunk_id IN ({','.join('?' * len(part))}){only}", part))
        return out

    def set_cell(self, item_id: str, aspect: str, chunk_id: str, source: str) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO graph_cells(item_id, aspect, chunk_id, source) VALUES (?, ?, ?, ?)",
                         (item_id, aspect, chunk_id, source))

    def cells(self, item_ids: Iterable[str]) -> Dict[str, Dict[str, Tuple[str, str]]]:
        ids = list(dict.fromkeys(item_ids))
        out: Dict[str, Dict[str, Tuple[str, str]]] = {}
        with self._conn() as conn:
            for part in _chunks(ids):
                for item_id, aspect, chunk_id, source in conn.execute(
                        f"SELECT item_id, aspect, chunk_id, source FROM graph_cells WHERE item_id IN ({','.join('?' * len(part))})", part):
                    out.setdefault(item_id, {})[aspect] = (chunk_id, source)
        return out

    def set_running_steps(self, steps: List[str]) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM graph_run")
            conn.executemany("INSERT OR REPLACE INTO graph_run(step) VALUES (?)", [(s,) for s in steps])

    def running_steps(self) -> List[str]:
        with self._conn() as conn:
            return [r[0] for r in conn.execute("SELECT step FROM graph_run ORDER BY step")]

    # -- item vectors -----------------------------------------------------

    def set_item_vector(self, item_id: str, vector: np.ndarray) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO graph_vectors(item_id, vector) VALUES (?, ?)",
                         (item_id, _unit(vector).tobytes()))

    def has_item_vector(self, item_id: str) -> bool:
        with self._conn() as conn:
            return conn.execute("SELECT 1 FROM graph_vectors WHERE item_id = ?", (item_id,)).fetchone() is not None

    # shortcut: compares against every stored vector on each call, fine to a few thousand papers; use a vector index when slow.
    def nearest_items(self, item_id: str, k: int) -> List[Tuple[str, float]]:
        with self._conn() as conn:
            row = conn.execute("SELECT vector FROM graph_vectors WHERE item_id = ?", (item_id,)).fetchone()
            if row is None:
                return []
            query = np.frombuffer(row[0], dtype=np.float32)
            best: List[Tuple[str, float]] = []
            last = 0
            while True:
                page = conn.execute(
                    "SELECT rowid, item_id, vector FROM graph_vectors WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last, VECTOR_PAGE)).fetchall()
                if not page:
                    break
                last = page[-1][0]
                scores = np.vstack([np.frombuffer(r[2], dtype=np.float32) for r in page]) @ query
                best += [(r[1], float(s)) for r, s in zip(page, scores) if r[1] != item_id]
                best = sorted(best, key=lambda x: -x[1])[:k]
        return best

    # -- mentions, their groups (things) and the review list ----------------

    def replace_mentions(self, item_id: str, mentions: List[Mention], kinds: Optional[Iterable[str]] = None) -> None:
        """Replace one paper's mentions, and drop its review pairs. With `kinds`, only those kinds."""
        only, args = "", []
        if kinds is not None:
            args = list(kinds)
            only = f" AND kind IN ({','.join('?' * len(args))})"
        with self._conn() as conn:
            conn.execute(f"DELETE FROM graph_mentions WHERE item_id = ?{only}", [item_id, *args])
            conn.execute(f"DELETE FROM graph_review WHERE (a_item = ? OR b_item = ?){only}", [item_id, item_id, *args])
            conn.executemany(
                "INSERT OR REPLACE INTO graph_mentions(item_id, kind, wording, item_key, surface, chunk_id, start, end,"
                " role, vector, group_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(m.item_id, m.kind, m.wording, m.item_key, m.surface, m.chunk_id, m.start, m.end, m.role,
                  None if m.vector is None else _unit(m.vector).tobytes(), m.group_id) for m in mentions])

    def mentions(self, kinds: Optional[Iterable[str]] = None, item_ids: Optional[Iterable[str]] = None,
                 vectors: bool = True) -> List[Mention]:
        """vectors=False leaves them unread (None): the reader's views never need them."""
        where, args = [], []
        if kinds is not None:
            args = list(kinds)
            where.append(f"kind IN ({','.join('?' * len(args))})")
        cols = "item_id, kind, wording, item_key, surface, chunk_id, start, end, role, " + ("vector" if vectors else "NULL") + ", group_id"
        out: List[Mention] = []
        with self._conn() as conn:
            for part in ([None] if item_ids is None else _chunks(list(dict.fromkeys(item_ids)))):
                clauses = where + ([] if part is None else [f"item_id IN ({','.join('?' * len(part))})"])
                rows = conn.execute(f"SELECT {cols} FROM graph_mentions"
                                    + (" WHERE " + " AND ".join(clauses) if clauses else ""),
                                    args + (part or []))
                out += [Mention(r[0], r[1], r[2], r[3] or "", r[4] or "", r[5] or "", r[6] or 0, r[7] or 0,
                                r[8] or "mentions", None if r[9] is None else np.frombuffer(r[9], dtype=np.float32), r[10])
                        for r in rows]
        return sorted(out, key=lambda m: (m.kind, m.item_id, m.wording))

    def new_group(self, kind: str) -> int:
        with self._conn() as conn:
            return conn.execute("INSERT INTO graph_things(kind) VALUES (?)", (kind,)).lastrowid

    def assign_groups(self, groups: Dict[Tuple[str, str, str], Optional[int]]) -> None:
        with self._conn() as conn:
            conn.executemany("UPDATE graph_mentions SET group_id = ? WHERE item_id = ? AND kind = ? AND wording = ?",
                             [(g, *key) for key, g in groups.items()])

    def clear_groups(self, kind: str) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE graph_mentions SET group_id = NULL WHERE kind = ?", (kind,))
            conn.execute("DELETE FROM graph_things WHERE kind = ?", (kind,))
            conn.execute("DELETE FROM graph_review WHERE kind = ?", (kind,))

    def replace_kind_groups(self, kind: str, groups: List[List[Mention]], broader: List[Tuple[int, int]],
                            review: List[ReviewPair]) -> None:
        """One kind's grouping, written in one transaction: its old groups and review pairs go, each list in
        `groups` becomes a group, and `broader` holds (narrower, broader) as indices into `groups`. A failure
        leaves the previous groups as they were."""
        with self._conn() as conn:  # an error skips the commit, so the connection closes with the old groups intact
            conn.execute("UPDATE graph_mentions SET group_id = NULL WHERE kind = ?", (kind,))
            conn.execute("DELETE FROM graph_things WHERE kind = ?", (kind,))
            conn.execute("DELETE FROM graph_review WHERE kind = ?", (kind,))
            ids = [conn.execute("INSERT INTO graph_things(kind) VALUES (?)", (kind,)).lastrowid for _ in groups]
            conn.executemany("UPDATE graph_mentions SET group_id = ? WHERE item_id = ? AND kind = ? AND wording = ?",
                             [(g, m.item_id, m.kind, m.wording) for g, ms in zip(ids, groups) for m in ms])
            conn.executemany("UPDATE graph_things SET broader = ? WHERE group_id = ?", [(ids[b], ids[n]) for n, b in broader])
            conn.executemany(
                "INSERT INTO graph_review(kind, a_item, a_wording, b_item, b_wording, score) VALUES (?, ?, ?, ?, ?, ?)",
                [(p.kind, p.a_item, p.a_wording, p.b_item, p.b_wording, p.score) for p in review])

    def prune_groups(self) -> None:
        with self._conn() as conn:
            _prune_groups(conn)

    def group_kinds(self) -> Dict[int, str]:
        with self._conn() as conn:
            return dict(conn.execute("SELECT group_id, kind FROM graph_things"))

    def set_broader(self, group_id: int, broader: Optional[int]) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE graph_things SET broader = ? WHERE group_id = ?", (broader, group_id))

    def broader_links(self) -> Dict[int, int]:
        with self._conn() as conn:
            return dict(conn.execute("SELECT group_id, broader FROM graph_things WHERE broader IS NOT NULL"))

    def add_review(self, pairs: List[ReviewPair]) -> None:
        with self._conn() as conn:
            conn.executemany(
                "INSERT INTO graph_review(kind, a_item, a_wording, b_item, b_wording, score) VALUES (?, ?, ?, ?, ?, ?)",
                [(p.kind, p.a_item, p.a_wording, p.b_item, p.b_wording, p.score) for p in pairs])

    def review_pairs(self) -> List[ReviewPair]:
        with self._conn() as conn:
            return [ReviewPair(*r) for r in conn.execute(
                "SELECT review_id, kind, a_item, a_wording, b_item, b_wording, score FROM graph_review"
                " ORDER BY score DESC, review_id")]

    def take_review(self, review_id: int) -> Optional[ReviewPair]:
        with self._conn() as conn:
            row = conn.execute("SELECT review_id, kind, a_item, a_wording, b_item, b_wording, score"
                               " FROM graph_review WHERE review_id = ?", (review_id,)).fetchone()
            conn.execute("DELETE FROM graph_review WHERE review_id = ?", (review_id,))
        return None if row is None else ReviewPair(*row)

    # -- facts ------------------------------------------------------------

    def set_facts(self, facts: ItemFacts) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO graph_items(item_id, item_key, group_id, title, year, doi, tags,"
                " collections, authors, related) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (facts.item_id, facts.item_key, facts.group_id, facts.title, facts.year, facts.doi,
                 json.dumps(facts.tags), json.dumps(facts.collections), json.dumps(facts.authors),
                 json.dumps(facts.related)))

    def facts(self, item_ids: Optional[Iterable[str]] = None) -> Dict[str, ItemFacts]:
        cols = "item_id, item_key, group_id, title, year, doi, tags, collections, authors, related"
        rows: list = []
        with self._conn() as conn:
            if item_ids is None:
                rows = conn.execute(f"SELECT {cols} FROM graph_items ORDER BY rowid").fetchall()
            else:
                for part in _chunks(list(dict.fromkeys(item_ids))):
                    rows += conn.execute(
                        f"SELECT {cols} FROM graph_items WHERE item_id IN ({','.join('?' * len(part))})", part)
        return {r[0]: ItemFacts(r[0], r[1] or "", r[2], r[3] or "", r[4], r[5] or "", json.loads(r[6]),
                                json.loads(r[7]), [tuple(a) for a in json.loads(r[8])], json.loads(r[9]))
                for r in rows}

    # -- progress ---------------------------------------------------------

    def mark_done(self, item_id: str, step: str) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR IGNORE INTO graph_progress(item_id, step) VALUES (?, ?)", (item_id, step))

    def unmark(self, item_id: str, step: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM graph_progress WHERE item_id = ? AND step = ?", (item_id, step))

    def pending(self, step: str, item_ids: Iterable[str]) -> List[str]:
        ids = list(item_ids)
        done: set = set()
        with self._conn() as conn:
            for part in _chunks(ids):
                done.update(r[0] for r in conn.execute(
                    f"SELECT item_id FROM graph_progress WHERE step = ? AND item_id IN ({','.join('?' * len(part))})",
                    [step, *part]))
        return [i for i in ids if i not in done]

    def forget(self, step: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM graph_progress WHERE step = ?", (step,))

    def count_done(self, step: str) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM graph_progress WHERE step = ?", (step,)).fetchone()[0]
