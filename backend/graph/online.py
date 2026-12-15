"""Citations read from the reference lists Semantic Scholar holds, matched to indexed papers."""
import re
from typing import Any, Dict, List

from backend import desk
from backend.graph.store import ItemFacts, Link

_PREFIX = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.I)


def clean_doi(doi: str) -> str:
    return _PREFIX.sub("", doi or "").strip().lower()


def _detail(entry: Dict[str, Any]) -> str:
    authors = entry.get("authors") or []
    who = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")
    year = entry.get("year") or "n.d."
    title = entry.get("title") or ""
    return f"Listed by Semantic Scholar: {who} ({year}). {title}." if who else f"Listed by Semantic Scholar: {title} ({year})."


def online_links(item_id: str, references: List[Dict[str, Any]], facts: Dict[str, ItemFacts]) -> List[Link]:
    others = {i: f for i, f in facts.items() if i != item_id}
    dois = {clean_doi(f.doi): i for i, f in others.items() if clean_doi(f.doi)}
    titles = {f.title: i for i, f in others.items() if f.title}
    links: Dict[str, Link] = {}
    for entry in desk.mark_owned([dict(r) for r in references], dois, titles):
        owned = entry["owned_item_id"]
        if not owned or owned in links:
            continue
        paper = others[owned]
        by_doi = bool(entry.get("doi")) and clean_doi(entry["doi"]) == clean_doi(paper.doi)
        if not by_doi and entry.get("year") and paper.year and entry["year"] != paper.year:
            continue
        links[owned] = Link(item_id, owned, "cites", detail=_detail(entry))
    return list(links.values())
