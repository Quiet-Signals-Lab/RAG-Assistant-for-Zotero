"""The reader's corrections to the connections, kept in their profile (the file cannot be rebuilt)."""
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from backend.graph.jobs import THING_KINDS

MENTION_LIMIT = 500
NAME_LIMIT = 120


class Corrections:
    KINDS = ("not_connected", "same", "different", "kind_of", "not_this", "rename")
    # the fields each kind must carry
    _FIELDS = {"not_connected": ("a_key", "b_key", "link")}
    # the paper or mention names shown beside a correction, so it stays readable once the paper leaves the library
    _LABELS = ("a_label", "b_label", "label")
    _SIDES = ("same", "different", "kind_of")  # a and b are lists of mention references
    _MENTION_KEYS = ("item_key", "kind", "wording")
    LABEL_LIMIT = 200

    def __init__(self, load: Callable[[], Dict[str, Any]], save: Callable[[Dict[str, Any]], bool],
                 lock: Optional[threading.Lock] = None):
        self._load = load
        self._save = save
        self._lock = lock or threading.Lock()  # the same lock Maps holds: both rewrite the whole file

    def _state(self) -> Dict[str, Any]:
        state = dict(self._load() or {})
        state["version"] = 1
        rows = state.get("corrections")
        state["corrections"] = list(rows) if isinstance(rows, list) else []  # a hand-edited file may hold anything
        state.setdefault("maps", [])
        return state

    def _write(self, state: Dict[str, Any]) -> None:
        # Nothing is held in memory, so a failed write would drop the correction without a word.
        if not self._save(state):
            raise OSError("could not save the corrections")

    def add(self, kind: str, data: Dict[str, Any]) -> Dict[str, Any]:
        if kind not in self.KINDS:
            raise ValueError(f"unknown correction: {kind}")
        # only the kind's own fields are kept, so a body cannot set the id or add keys
        row = {"id": uuid.uuid4().hex, "kind": kind, "at": datetime.now(timezone.utc).isoformat(),
               **self._checked(kind, data),
               **{f: data[f][:self.LABEL_LIMIT] for f in self._LABELS if isinstance(data.get(f), str)}}
        with self._lock:
            state = self._state()
            state["corrections"].append(row)
            self._write(state)
        return row

    @classmethod
    def _mention(cls, ref: Any) -> Dict[str, str]:
        if (not isinstance(ref, dict) or any(not isinstance(ref.get(f), str) or not ref[f] for f in cls._MENTION_KEYS)
                or ref["kind"] not in THING_KINDS):
            raise ValueError("a mention needs item_key, kind and wording, each as text, and a known kind")
        return {f: ref[f] for f in cls._MENTION_KEYS}

    @classmethod
    def _checked(cls, kind: str, data: Dict[str, Any]) -> Dict[str, Any]:
        if kind in cls._SIDES:
            sides = {}
            for side in ("a", "b"):
                refs = data.get(side)
                if not isinstance(refs, list) or not 0 < len(refs) <= MENTION_LIMIT:
                    raise ValueError(f"{kind} needs {side} as a list of 1 to {MENTION_LIMIT} mentions")
                sides[side] = [cls._mention(r) for r in refs]
            if len({r["kind"] for refs in sides.values() for r in refs}) != 1:
                raise ValueError(f"{kind} compares mentions of one kind")
            return sides
        if kind in ("not_this", "rename"):
            out = {"mention": cls._mention(data.get("mention"))}
            if kind == "rename":
                name = data.get("name")
                name = name.strip() if isinstance(name, str) else ""
                if not 0 < len(name) <= NAME_LIMIT:
                    raise ValueError(f"rename needs a name of 1 to {NAME_LIMIT} characters")
                out["name"] = name
            return out
        fields = cls._FIELDS[kind]
        if any(not isinstance(data.get(f), str) or not data[f] for f in fields):
            raise ValueError(f"{kind} needs {', '.join(fields)}, each as text")
        out = {f: data[f] for f in fields}
        words = [data.get(f) for f in ("a_wording", "b_wording")]
        if any(w is not None for w in words):  # one shared thing: both mentions or neither
            if any(not isinstance(w, str) or not w for w in words):
                raise ValueError("not_connected needs a_wording and b_wording together, each as text")
            out.update(a_wording=words[0], b_wording=words[1])
        return out

    def undo(self, correction_id: str) -> bool:
        with self._lock:
            state = self._state()
            kept = [r for r in state["corrections"] if not (isinstance(r, dict) and r.get("id") == correction_id)]
            if len(kept) == len(state["corrections"]):
                return False
            state["corrections"] = kept
            self._write(state)
            return True

    def all(self) -> List[Dict[str, Any]]:
        return [r for r in self._state()["corrections"] if isinstance(r, dict)][::-1]

    def _not_connected(self) -> List[Dict[str, Any]]:
        # one bad row must not make every graph read fail, so rows that lack their fields are skipped
        fields = self._FIELDS["not_connected"]
        return [r for r in self._state()["corrections"]
                if isinstance(r, dict) and r.get("kind") == "not_connected"
                and all(isinstance(r.get(f), str) and r[f] for f in fields)]

    def hidden(self) -> Set[Tuple[str, str, str]]:
        return {(*sorted((r["a_key"], r["b_key"])), r["link"]) for r in self._not_connected()
                if "a_wording" not in r and "b_wording" not in r}

    def hidden_mentions(self) -> Set[Tuple[str, str, str, str, str]]:
        out = set()
        for r in self._not_connected():
            if isinstance(r.get("a_wording"), str) and r["a_wording"] and isinstance(r.get("b_wording"), str) and r["b_wording"]:
                (ka, wa), (kb, wb) = sorted([(r["a_key"], r["a_wording"]), (r["b_key"], r["b_wording"])])
                out.add((ka, kb, r["link"], wa, wb))
        return out
