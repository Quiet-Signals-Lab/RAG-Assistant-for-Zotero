"""Repairs an answer's citation marks after it is written, without a model.

Small models cite "Lipton (2018)" instead of [1], or a number that is not one of the sources they were given.
The author-year wording stays; its number is added. Numbers that name no source are dropped."""
import bisect
import re
import unicodedata
from collections import defaultdict
from typing import Dict, List

CODE = re.compile(r"(```.*?(?:```|\Z)|`[^`\n]*`)", re.S)
MARK = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
UNKNOWN = re.compile(r"([ \t]*)" + MARK.pattern + r"([ \t]*)")
# A full stop ends a sentence unless it ends "et al." or an initial; a new line always does.
SENTENCE = re.compile(r"(?<=[.!?])(?<!\bal\.)(?<!\b[A-Z]\.)[ \t]+(?=[^\W\d_a-z])|\n")
NAME = r"(?:(?:van|von|de|der|den|del|della|di|da|du|la|le|al|el|bin|ibn|ter|ten)\s+)*[^\W\d_][\w'’\-]*"
MORE = rf"(?:,?\s+et\s+al\.?|\s+(?:&|and)\s+{NAME})?"
NARRATIVE = re.compile(rf"(?P<name>{NAME}){MORE}\s*\(\s*(?P<year>\d{{4}})[a-z]?\s*\)", re.I)
WORK = re.compile(rf"^\s*(?:(?:e\.g\.|see|cf\.|also)[,\s]+)?(?P<name>{NAME}){MORE},?\s+(?P<year>\d{{4}})[a-z]?\b", re.I)
PARENS = re.compile(r"\(([^()]*)\)")
# About a fifth of answer sentences had no number: the model cites once and writes on (2026-12-14).
POINTS_BACK = re.compile(r"(?:it|its|they|their|this|these|those|he|she|the (?:paper|papers|authors|author|study|work|article|approach|method|model|results|findings|same paper|same study))(?: also)?\b", re.I)


def _fold(name: str) -> str:
    name = re.sub(r"['’]s$", "", name.strip())
    return "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c)).casefold()


def repair(answer: str, sources: List[Dict]) -> str:
    """`answer` with a mark added after each author-year mention that names one source, and the marks that
    name none removed. `sources`: dicts with id, authors ("Wen & Li", "Lermen et al.") and year."""
    if not sources:
        return answer
    known = {int(s["id"]) for s in sources}
    by_work = defaultdict(set)
    for s in sources:
        year = re.search(r"\d{4}", str(s.get("year") or ""))
        first = re.split(r"\s*(?:&|\band\b|\bet al\b|,|;)\s*", s.get("authors") or "")[0]
        if year and first:
            by_work[(_fold(first), year.group())].add(int(s["id"]))
    return "".join(part if i % 2 else _repair_prose(part, known, by_work) for i, part in enumerate(CODE.split(answer)))


def _repair_prose(text: str, known: set, by_work: dict) -> str:
    def drop_unknown(m):
        nums = re.split(r"\s*,\s*", m.group(2))
        if any(int(n) == 0 or len(n) > 3 for n in nums):  # "[0, 1]" is an interval and "[2018]" a year, not sources
            return m.group(0)
        kept = [n for n in nums if int(n) in known]
        if kept:
            return f"{m.group(1)}[{m.group(2) if len(kept) == len(nums) else ', '.join(kept)}]{m.group(3)}"
        if m.start() == 0 or text[m.start() - 1] == "\n":
            return m.group(1)
        return m.group(1) + m.group(3) if text[m.end():m.end() + 1] == "[" else m.group(3)  # "x [9][1]" keeps its space
    text = UNKNOWN.sub(drop_unknown, text)

    # Each mention's end and the number of the one source it names, if exactly one.
    found = []
    for m in NARRATIVE.finditer(text):
        found.append((m.start(), m.end(), [m]))
    for p in PARENS.finditer(text):
        works = [WORK.match(w) for w in p.group(1).split(";")]
        if all(works):
            found.append((p.start(), p.end(), works))
    starts = [m.end() for m in SENTENCE.finditer(text)]
    added, inserts = set(), []
    for start, end, works in found:
        sentence = bisect.bisect_right(starts, start)
        lo = starts[sentence - 1] if sentence else 0
        hi = starts[sentence] if sentence < len(starts) else len(text)
        have = {int(n) for g in MARK.findall(text[lo:hi]) for n in re.split(r"\s*,\s*", g)}
        marks = ""
        for w in works:
            ids = by_work.get((_fold(w.group("name")), w.group("year")), ())
            n = next(iter(ids)) if len(ids) == 1 else None
            if n is not None and n not in have and (sentence, n) not in added:
                added.add((sentence, n))
                marks += f"[{n}]"
        if marks:
            inserts.append((end, " " + marks))
    for end, marks in sorted(inserts, reverse=True):
        text = text[:end] + marks + text[end:]
    return _inherit_marks(text)


def _inherit_marks(text: str) -> str:
    """A sentence that opens by pointing back at the sentence before it, in the same paragraph, takes that sentence's marks."""
    seps = list(SENTENCE.finditer(text))
    spans = list(zip([0] + [s.end() for s in seps], [s.start() for s in seps] + [len(text)]))
    cited, inserts = [], []  # the numbers each sentence cites, its own or inherited
    for i, (lo, hi) in enumerate(spans):
        sentence = text[lo:hi]
        own = list(dict.fromkeys(int(n) for g in MARK.findall(sentence) for n in re.split(r"\s*,\s*", g)))
        if not own and i and cited[i - 1] and text[seps[i - 1].start()] != "\n" and len(sentence.split()) >= 4 \
                and POINTS_BACK.match(sentence.lstrip()):
            body = sentence.rstrip()
            at = lo + len(body) - (1 if body.endswith((".", "!", "?")) else 0)
            inserts.append((at, " " + "".join(f"[{n}]" for n in cited[i - 1])))
            own = cited[i - 1]
        cited.append(own)
    for at, marks in reversed(inserts):
        text = text[:at] + marks + text[at:]
    return text
