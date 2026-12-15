"""Find a library's titles and DOIs in a paper's reference-list text."""

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

BEFORE = 250  # characters of context before a match (entry text, number, surname)
AFTER = 150  # characters of entry text after a match
YEAR_WINDOW = 250
AUTHOR_YEAR_GAP = 60


@dataclass(frozen=True)
class CatalogueEntry:
    item_id: str
    title: str
    doi: str
    surname: str
    year: Optional[int]


@dataclass(frozen=True)
class Citation:
    cited: str
    entry: str
    number: Optional[int]


def norm_with_map(text: str) -> Tuple[str, List[int]]:
    """Lowercase letters and digits, one space per run of anything else, line-break
    hyphens removed. Also returns, per output character, its index in `text`."""
    out: List[str] = []
    starts: List[int] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isalnum():
            for c in ch.lower():
                out.append(c)
                starts.append(i)
            i += 1
            continue
        if ch == "-" and i > 0 and text[i - 1].isalpha() and i + 1 < n and text[i + 1].isspace():
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j].isalpha():
                i = j
                continue
        if out and out[-1] != " ":
            out.append(" ")
            starts.append(i)
        i += 1
    if out and out[-1] == " ":
        out.pop()
        starts.pop()
    return "".join(out), starts


def norm(text: str) -> str:
    return norm_with_map(text)[0]


def _entry_text(text: str, start: int, end: int) -> str:
    lo, hi = max(0, start - BEFORE), min(len(text), end + AFTER)
    if lo > 0 and not text[lo - 1].isspace():
        while lo < start and not text[lo].isspace():
            lo += 1
    if hi < len(text) and not text[hi].isspace():
        while hi > end and not text[hi - 1].isspace():
            hi -= 1
    return text[lo:hi].strip()


def _number_before(text: str, start: int) -> Optional[int]:
    found = re.findall(r"\[(\d+)\]", text[max(0, start - BEFORE):start])
    return int(found[-1]) if found else None


def _has_word(text: str, word: str, lo: int, hi: int) -> bool:
    """Whether `word` is a whole word of text[lo:hi]; a word cut off by either edge does not count."""
    lo, hi = max(0, lo), min(len(text), hi)
    window = text[lo:hi]
    if lo > 0 and text[lo - 1] != " ":
        window = window.partition(" ")[2]
    if hi < len(text) and text[hi] != " ":
        window = window.rpartition(" ")[0]
    return " " + word + " " in " " + window + " "


def _title_match(entry: CatalogueEntry, normalised: str) -> Optional[Tuple[int, int]]:
    """Span of the title in the normalised text, or None. Short titles need backup."""
    title = norm(entry.title)
    words = len(title.split())
    if words < 2:
        return None
    padded, needle, pos = " " + normalised + " ", " " + title + " ", 0
    while (idx := padded.find(needle, pos)) != -1:
        start, end = idx, idx + len(title)  # padded idx of the leading space == unpadded idx of the title
        pos = idx + 1
        if words >= 4:
            return start, end
        surname = norm(entry.surname)
        if not surname or entry.year is None:
            return None
        if _has_word(normalised, surname, start - BEFORE, start) and \
                _has_word(normalised, str(entry.year), start - YEAR_WINDOW, end + YEAR_WINDOW):
            return start, end
    return None


def _find_doi(lowered: str, doi: str) -> int:
    """Index of the DOI in the lowered text, or -1. A DOI that continues into more DOI characters
    belongs to a longer DOI (10.1007/x_1 inside 10.1007/x_13); a full stop closing a sentence does not count."""
    pattern = re.escape(doi.lower()) + r"(?![A-Za-z0-9_\-]|\.[A-Za-z0-9])"
    m = re.search(pattern, lowered)
    return m.start() if m else -1


def find_citations(reference_text: str, catalogue: Iterable[CatalogueEntry], own_id: str) -> List[Citation]:
    normalised, starts = norm_with_map(reference_text)
    lowered = reference_text.lower()
    found: List[Citation] = []
    for entry in catalogue:
        if entry.item_id == own_id:
            continue
        span = _title_match(entry, normalised)
        if span:
            start, end = starts[span[0]], starts[span[1] - 1] + 1
        elif entry.doi and (at := _find_doi(lowered, entry.doi)) != -1:
            start, end = at, at + len(entry.doi)
        else:
            continue
        found.append(Citation(entry.item_id, _entry_text(reference_text, start, end),
                              _number_before(reference_text, start)))
    return found


def citing_passage(citation: Citation, cited: CatalogueEntry, passages: List[Tuple[str, str]]) -> str:
    """The id of the first passage that cites the item, by [n] then by author and year."""
    if citation.number is not None:
        for pid, text in passages:
            for group in re.findall(r"\[([\d,\s]+)\]", text):
                if citation.number in {int(x) for x in re.findall(r"\d+", group)}:
                    return pid
    surname = norm(cited.surname)
    if surname and cited.year is not None:
        for pid, text in passages:
            n = " " + norm(text) + " "
            at = n.find(" " + surname + " ")
            while at != -1:
                after = at + 1 + len(surname)
                if str(cited.year) in n[after:after + AUTHOR_YEAR_GAP]:
                    return pid
                at = n.find(" " + surname + " ", at + 1)
    return ""
