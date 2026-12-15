"""The reader's saved maps, kept in their profile next to the corrections (the file cannot be rebuilt)."""
import math
import re
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

MAX_MAPS = 100
MAX_PAPERS = 60
MAX_ID_DIGITS = 20
LAYOUTS = ("connection", "year", "author")
_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


def _year(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 2999 else None


def _text(value: Any, limit: int) -> Optional[str]:
    return value[:limit] if isinstance(value, str) and value else None


def clean_settings(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    kinds = raw.get("kinds")
    kinds = [k[:40] for k in kinds if isinstance(k, str) and k] if isinstance(kinds, list) else []
    return {"kinds": kinds[:30], "year_from": _year(raw.get("year_from")), "year_to": _year(raw.get("year_to")),
            "collection": _text(raw.get("collection"), 200)}


def _number(value: Any) -> Optional[float]:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)  # an integer beyond float range raises OverflowError
    except OverflowError:
        return None
    return round(number, 1) if math.isfinite(number) else None


def _ids(value: Any) -> List[str]:
    # 20 digits is far more than a Zotero item id, and keeps graph.json from growing without bound
    found = [i for i in value if isinstance(i, str) and i.isascii() and i.isdigit() and len(i) <= MAX_ID_DIGITS] \
        if isinstance(value, list) else []
    return list(dict.fromkeys(found))  # duplicates dropped, order kept


def clean_map(data: Any) -> Dict[str, Any]:
    """What a map holds, and nothing else; raises ValueError with a message for the reader."""
    data = data if isinstance(data, dict) else {}
    name = " ".join(str(data.get("name") or "").split())[:80]
    if not name:
        raise ValueError("Give the map a name.")
    item_ids = _ids(data.get("item_ids"))
    if not 1 <= len(item_ids) <= MAX_PAPERS:
        raise ValueError(f"A map holds between 1 and {MAX_PAPERS} papers.")
    layout = data.get("layout", "connection")
    if layout not in LAYOUTS:
        raise ValueError("That arrangement is not one of the map's layouts.")
    inside = set(item_ids)
    tags: List[Dict[str, Any]] = []
    for tag in data.get("colour_tags") if isinstance(data.get("colour_tags"), list) else []:
        if not isinstance(tag, dict):
            continue
        kind, tag_name, colour = _text(tag.get("kind"), 40), _text(tag.get("name"), 200), tag.get("colour")
        if (kind and tag_name and isinstance(colour, int) and not isinstance(colour, bool) and 0 <= colour <= 7
                and all(colour != t["colour"] for t in tags)):
            tags.append({"kind": kind, "name": tag_name, "colour": colour})
    positions: Dict[str, Dict[str, float]] = {}
    raw_positions = data.get("positions") if isinstance(data.get("positions"), dict) else {}
    for item_id, spot in raw_positions.items():
        if item_id in inside and isinstance(spot, dict):
            x, y = _number(spot.get("x")), _number(spot.get("y"))
            if x is not None and y is not None:
                positions[item_id] = {"x": x, "y": y}
    return {"name": name, "item_ids": item_ids, "seeds": [i for i in _ids(data.get("seeds")) if i in inside],
            "settings": clean_settings(data.get("settings")), "colour_tags": tags, "layout": layout,
            "positions": positions}


class Maps:
    def __init__(self, load: Callable[[], Dict[str, Any]], save: Callable[[Dict[str, Any]], bool],
                 lock: Optional[threading.Lock] = None):
        self._load = load
        self._save = save
        self._lock = lock or threading.Lock()  # pass the lock Corrections holds too: both rewrite the same file

    def _state(self) -> Dict[str, Any]:
        state = dict(self._load() or {})
        rows = state.get("maps")
        state["maps"] = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []  # a hand-edited file may hold anything
        return state  # version and corrections ride through untouched

    def _write(self, state: Dict[str, Any]) -> None:
        if not self._save(state):
            raise OSError("Could not save the map.")

    def all(self) -> List[Dict[str, Any]]:
        return self._state()["maps"][::-1]  # a replaced map moves to the end, so the last row is the newest

    def put(self, map_id: str, data: Any) -> Dict[str, Any]:
        if not isinstance(map_id, str) or not _ID.match(map_id):
            raise ValueError("That is not a valid map id.")
        row = {"id": map_id, "at": datetime.now(timezone.utc).isoformat(), **clean_map(data)}
        with self._lock:
            state = self._state()
            others = [m for m in state["maps"] if m.get("id") != map_id]
            if len(others) >= MAX_MAPS:
                raise ValueError(f"There are already {MAX_MAPS} saved maps. Delete one first.")
            state["maps"] = others + [row]
            self._write(state)
        return row

    def delete(self, map_id: str) -> bool:
        with self._lock:
            state = self._state()
            kept = [m for m in state["maps"] if m.get("id") != map_id]
            if len(kept) == len(state["maps"]):
                return False
            state["maps"] = kept
            self._write(state)
            return True
