"""Works cited by two or more papers, found in the stored reference lists with no model and no network,
and the papers that cite the same ones."""
import re
import unicodedata
from collections import Counter
from typing import Dict, List, Optional, Tuple

from backend.graph.store import GraphStore, Work

AGREEMENT = 0.7  # share of a work's papers that must have the same word before it, and the same year beside it
MIN_WORDS = 3  # a title of one or two words is skipped
MAX_CHARS = 250
MIN_SHARED = 2  # works two papers must share to be connected
MAX_CITERS = 30  # a work cited by more papers than this says little about any two of them

# sentence ends, double quotation marks, years
_CUT = re.compile(r"[.?!]\s|[\"“”]|\(?\b(?:19|20)\d\d[a-z]?\b\)?")
_YEAR = re.compile(r"\b((?:19|20)\d\d)[a-z]?\b")
_YEAR_BEFORE = re.compile(r"\(?\b((?:19|20)\d\d)[a-z]?\b\)?[.,:;]?\s*$")
_TRIM = re.compile(r"^(?:\[\d+\]|\d+\.)?[\s,;:.\-–—()\[\]]*|[\s,;:.\-–—()\[\]]*$")
# publisher and venue lines are told by their words, page ranges and dates, never by what the work is about
_VENUE = re.compile(
    r"^in\b|\bet al\b|\b(?:proceedings|proc|conference|workshop|symposium|journal|transactions|advances|annual|association|"
    r"society|institute|university|press|publishers?|springer|elsevier|wiley|magazine|letters|bulletin|arxiv|preprint|"
    r"corr|pages?|pp|vols?|volume|editors?|eds?|thesis|retrieved|available|accessed|url|https?|www|doi|isbn|ieee|acm|"
    r"siam|neurips|nips|icml|iclr|acl|emnlp|naacl|cvpr|iccv|eccv|aaai|ijcai|kdd|sigir)\b"
    r"|\d\s*[–-]\s*\d|,\s*[A-Z]$|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d", re.I)
_PARTICLES = {"and", "&", "et", "al", "de", "van", "von", "der", "den", "la", "le", "di", "da", "du", "jr", "bin", "el"}


def compact(text: str) -> str:
    """Lowercase letters and digits only, accents and ligatures folded: a line-break hyphen or a
    space a PDF dropped or added does not make two works of one."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if c.isalnum())


def _names(piece: str) -> bool:
    """A run of names: every word capitalised or a particle, and a comma or an "and" between them."""
    words = piece.replace(",", " , ").split()
    separated = "," in words or "&" in words or any(w.lower() == "and" for w in words)
    return separated and all(w == "," or w[0].isupper() or w.lower().strip(".") in _PARTICLES for w in words)


def _title(piece: str) -> bool:
    words = [w for w in piece.split() if any(c.isalpha() for c in w)]
    if len(words) < MIN_WORDS or len(piece) > MAX_CHARS or _VENUE.search(piece):
        return False
    return sum(c.isdigit() for c in piece) <= len(piece) // 5 and not _names(piece)


def _pieces(text: str):
    """(piece, word before it, year beside it) for every title-like piece of a reference list."""
    start = 0
    spans = [(m.start(), m.end()) for m in _CUT.finditer(text)]
    for cut, resume in spans + [(len(text), len(text))]:
        piece = _TRIM.sub("", text[start:cut])
        if _title(piece):
            before = text[max(0, start - 80):start]
            year = _YEAR_BEFORE.search(before) or _YEAR.search(text, cut, cut + 160)
            words = [w for w in map(compact, _YEAR_BEFORE.sub("", before).split()) if len(w) >= 3 and not w.isdigit()]
            yield piece, words[-1] if words else None, year.group(1) if year else None
        start = resume


def _agree(values: List[Optional[str]]) -> bool:
    top = Counter(v for v in values if v).most_common(1)
    return bool(top) and top[0][1] / len(values) > AGREEMENT


def find_works(references: Dict[str, str], titles: Dict[str, str]) -> List[Work]:
    """The works two or more of the papers cite. `references` is item_id -> reference-list text,
    `titles` item_id -> title, so a work that is a library paper is marked as owned."""
    seen: Dict[str, Dict[str, Tuple[str, Optional[str], Optional[str]]]] = {}
    for item_id, text in references.items():
        for piece, word, year in _pieces(text):
            seen.setdefault(compact(piece), {}).setdefault(item_id, (piece, word, year))
    owned = {compact(t): i for i, t in titles.items() if t}
    works = []
    for key, papers in seen.items():
        if len(papers) < 2 or not _agree([w for _, w, _ in papers.values()]) \
                or not _agree([y for _, _, y in papers.values()]):
            continue
        shown = Counter(p for p, _, _ in papers.values()).most_common(1)[0][0]
        works.append(Work(key, shown, owned.get(key, ""), sorted(papers)))
    return works


def shared_works(store: GraphStore, item_id: str) -> Dict[str, List[str]]:
    """The papers that share two or more works with `item_id`, each with the shared works' titles.
    A work cited by more than MAX_CITERS papers does not count."""
    found: Dict[str, List[str]] = {}
    for other, title in store.work_mates(item_id, MAX_CITERS):
        found.setdefault(other, []).append(title)
    return {o: sorted(t) for o, t in found.items() if len(t) >= MIN_SHARED}
