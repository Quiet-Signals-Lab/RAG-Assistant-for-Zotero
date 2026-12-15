"""MAP_REQUEST: the clerk job that reads a typed request into a map's settings.

The model fills a setting only from a value that exists on the map, and only when
the request backs it (docs/DESK_CLERK.md). With no model the settings stay as they were.
"""

import re
from typing import Any, Dict, List

from backend.clerk import GuardFailure, Job, Result
from backend.clerk_jobs import _choice

_SKIP = {"your", "same", "the", "and", "with"}
MAX_COLLECTIONS = 12
_YEAR = re.compile(r"\b(1[5-9]\d{2}|20\d{2})\b")


def _stems(text: str) -> set:
    # "citations" meets "Cites, cited by" on "cit"
    return {w[:3] for w in re.findall(r"[^\W\d_]{3,}", text.lower()) if w not in _SKIP}


def map_request_input(text: str, kinds: List[Dict[str, str]], collections: List[str], settings: Dict[str, Any]) -> Dict[str, Any]:
    text = " ".join((text or "").split())
    words = _stems(text)
    # a long list of names in the prompt is what small models copy from
    near = [c for c in collections if _stems(c) & words][:MAX_COLLECTIONS]
    return {"text": text, "kinds": kinds, "collections": near, "settings": settings}


def _prompt(d: Dict[str, Any]) -> str:
    kinds = "; ".join(f'"{k["id"]}" ({k["label"]})' for k in d["kinds"]) or "none"
    colls = ", ".join(f'"{c}"' for c in d["collections"]) or "none"
    return f"""Read a request about which links and papers a map of papers should show.

Request: "{d['text']}"

Fields:
- kinds: the kinds of link the request asks to see. Choose from: {kinds}. Empty when the request names no kind of link.
- year_from, year_to: only when the request limits years ("after 2018" gives year_from 2019, "up to 2015" gives year_to 2015). Otherwise null.
- collection: only a collection the request names. Choose from: {colls}. Otherwise null.

Example: "only citations since 2019" gives kinds ["cites"], year_from 2019, year_to null, collection null."""


def _schema(d: Dict[str, Any]) -> Dict[str, Any]:
    ids = [k["id"] for k in d["kinds"]]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["kinds", "year_from", "year_to", "collection"],
        "properties": {
            "kinds": _choice(ids, True, limit=max(6, len(ids))),
            "year_from": {"type": ["integer", "null"]},
            "year_to": {"type": ["integer", "null"]},
            "collection": _choice(d["collections"], False),
        },
    }


def _guard(out: Dict[str, Any], d: Dict[str, Any]) -> Dict[str, Any]:
    words = _stems(d["text"])
    settings = dict(d["settings"])
    collection = out["collection"] if out["collection"] in d["collections"] and _stems(out["collection"] or "") & words else None
    if collection:
        settings["collection"] = collection
    # the words that named the collection ("Thesis collection") do not also ask for a kind of link
    backing = words - _stems(collection or "") - ({"col"} if collection else set())
    labels = {k["id"]: k["label"] for k in d["kinds"]}
    kinds = [k for k in dict.fromkeys(out["kinds"]) if k in labels and _stems(f"{k} {labels[k]}") & backing]
    if kinds:
        settings["kinds"] = kinds
    stated = [int(y) for y in _YEAR.findall(d["text"])]
    for field in ("year_from", "year_to"):
        if out[field] is not None and any(abs(out[field] - y) <= 1 for y in stated):
            settings[field] = out[field]
    if settings["year_from"] is not None and settings["year_to"] is not None and settings["year_from"] > settings["year_to"]:
        raise GuardFailure("the years are the wrong way round")
    return settings


MAP_REQUEST = Job(
    name="map_request",
    prompt=_prompt,
    schema=_schema,
    guard=_guard,
    fallback=lambda d: dict(d["settings"]),
    max_tokens=120,
    timeout=8.0,
)


def message(result: Result, changed: bool) -> str:
    if result.source == "model":
        return "Updated the settings from your request." if changed else "Nothing in that request matches a setting here, so nothing was changed."
    if result.reason == "no_model":
        return "Reading a typed request needs a language model, and none is set up. Nothing was changed. Use the controls above."
    if result.reason.startswith("guard: the years"):
        return "Those years conflict with the current limit or with each other. Nothing was changed. Use the controls above."
    return "The language model could not read that request. Nothing was changed. Use the controls above."
