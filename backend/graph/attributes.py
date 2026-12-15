"""What two papers share by the reader's own filing: tags, collections, authors, related items."""
from typing import AbstractSet, Any, Dict, List, Tuple

from backend.graph.store import ItemFacts, Link

ATTRIBUTE_KINDS = ("tag", "collection", "author", "related")


def author_name(author: Tuple[str, str]) -> str:
    surname, initial = author
    return f"{surname}, {initial}." if initial else surname


def _names(f: ItemFacts) -> Dict[Tuple[str, str], str]:
    """(kind, match key) -> display name. Authors match ignoring case; the first spelling is kept."""
    names = {("tag", t): t for t in f.tags}
    names.update({("collection", c): c for c in f.collections})
    for au in f.authors:
        names.setdefault(("author", f"{au[0].lower()}|{au[1].lower()}"), author_name(au))
    return names


def attribute_links(a: ItemFacts, b: ItemFacts, skip: AbstractSet[Tuple[str, str]] = frozenset()) -> List[Link]:
    links = []
    names_b = _names(b)
    for (kind, key), name in _names(a).items():
        if (kind, key) in names_b and (kind, name) not in skip:
            links.append(Link(a.item_id, b.item_id, kind, detail=name))
    if b.item_id in a.related or a.item_id in b.related:
        links.append(Link(a.item_id, b.item_id, "related"))
    return links


def shared_attributes(facts: Dict[str, ItemFacts]) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for item_id, f in facts.items():
        for (kind, key), name in _names(f).items():
            g = groups.setdefault((kind, key), {"kind": kind, "name": name, "item_ids": []})
            g["item_ids"].append(item_id)
    return sorted((g for g in groups.values() if len(g["item_ids"]) > 1), key=lambda g: (g["kind"], g["name"]))
