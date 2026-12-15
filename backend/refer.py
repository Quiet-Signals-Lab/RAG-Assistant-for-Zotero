"""Works out which sources a chat message points at, and answers date-order questions, with rules and no model.

A later message says "the second one", "Lipton's paper" or "which of these" about the numbered sources of the last
answer. The rules are tried in a fixed order and the first that matches decides. When a message names no source,
or its pointing is ambiguous, the result is None and the turn is searched as before."""
import re
from typing import Dict, List, Optional

from backend.citation_repair import _fold

ORDINALS = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth"]
POSITION = {**{word: i + 1 for i, word in enumerate(ORDINALS)}, "former": 1, "latter": -1, "last": -1}
EXCLUDED = set(ORDINALS) | {
    "former", "latter", "last", "same", "other", "new", "old", "newest", "oldest", "latest", "earliest", "best",
    "main", "original", "whole", "cited",
}
ORD = "|".join(ORDINALS + ["latter", "former", "last"]) + r"|\d+(?:st|nd|rd|th)"
NOUN = r"papers?|stud(?:y|ies)|articles?|sources?|authors?|works?|surveys?|datasets?"
ORDINAL = re.compile(
    rf"\bthe\s+(?P<word>{ORD})\b(?:\s+(?P<count>two|three|ones?)\b)?(?:\s+(?P<noun>{NOUN})\b)?", re.I)
ORDINAL_DIGIT = re.compile(r"\d+(?:st|nd|rd|th)")
END = re.compile(r"\s*(?:[?.!,;:)]|$)")
JOIN_NEXT = re.compile(rf"\s+(?:and|or)\s+the\s+(?:{ORD})\b", re.I)
JOIN_PREV = re.compile(rf"\b(?:{ORD})\b(?:\s+(?:two|three))?\s+(?:and|or)\s+$", re.I)
NUMBER = re.compile(r"\[(\d+)\]")
CAPITAL = re.compile(r"[^\W\d_][\w'’\-]*")
ET_AL = re.compile(r"\s+et\s+al", re.I)
AUTHOR_SPLIT = re.compile(r"\s*(?:&|\band\b|\bet al\b|,|;)\s*", re.I)
WORD_PATTERN = r"[^\W_](?:[^\W_]|-)*"
WORD = re.compile(WORD_PATTERN)
TITLE_MENTION = re.compile(rf"\bthe\s+(?:({WORD_PATTERN})\s+(?:one|paper|study|survey)|(survey|benchmark|dataset))\b", re.I)
GROUP = re.compile(
    r"\b(?:these|those|them|both|either|all\s+of\s+them|each\s+of\s+them|any\s+of\s+them|which\s+of\s+the"
    r"|which\s+one|which\s+of\s+these|which\s+of\s+those|the\s+two|the\s+three|between\s+them|do\s+they"
    r"|does\s+either)\b", re.I)
NEWEST = re.compile(r"\b(?:newest|most\s+recent|latest|published\s+last|more\s+recent|newer)\b", re.I)
OLDEST = re.compile(r"\b(?:oldest|earliest|published\s+first|came\s+first|older|published\s+earlier)\b", re.I)


def resolve(message: str, last: List[Dict], all_sources: List[Dict]) -> Optional[List[int]]:
    """The numbers of the sources `message` points at, in ascending order, or None when it points at none
    or the pointing is ambiguous. `last`: the sources of the most recent answer, in number order.
    `all_sources`: every source of the conversation."""
    numbers = _by_number(message, all_sources)
    if numbers:
        return numbers
    phrases = [m for m in ORDINAL.finditer(message) if _is_pointer(message, m)]
    if phrases:
        return _by_ordinal(phrases, last)
    names = _by_surname(message, all_sources)
    if names is None:
        return None
    if names:
        return names
    titles = _by_title(message, all_sources)
    if titles:
        return titles
    if last and GROUP.search(message):
        return sorted({int(s["id"]) for s in last})
    return None


def date_order(message: str) -> Optional[str]:
    """"newest" or "oldest" when the message asks only for an order by date, else None. A comma, a semicolon or "and"
    means a second clause or request ("Which of these is the earliest, and what does it argue?"), which the model answers."""
    if len(message.split()) > 12 or re.search(r"[,;]|\band\b", message, re.I):
        return None
    newest, oldest = NEWEST.search(message), OLDEST.search(message)
    if bool(newest) == bool(oldest):
        return None
    return "newest" if newest else "oldest"


def by_year(sources: List[Dict], which: str) -> str:
    """The app's own answer to a date-order question about `sources` (two or more), from their years."""
    if which not in ("oldest", "newest"):
        raise ValueError(which)
    dated = [(_year(s), s) for s in sources if _year(s)]
    undated = [s for s in sources if not _year(s)]
    if len(dated) < 2:
        return f"I do not have the years to order these: {_and([_label(s, None) for s in sources])}."
    years = sorted({y for y, _ in dated}, reverse=which == "newest")
    groups = [[_label(s, y) for y, s in dated if y == year] for year in years]
    if len(groups) == 1:
        text = f"{_and(groups[0])} are {'both' if len(groups[0]) == 2 else 'all'} from {years[0]}."
    else:
        first = groups[0]
        head = f"By year, the {which} {'is' if len(first) == 1 else 'are'} {_and(first)}"
        if len(first) > 1:
            head += f", {'both' if len(first) == 2 else 'all'} from {years[0]}"
        text = head + "".join(f", then {_and(group)}" for group in groups[1:]) + "."
    if undated:
        text += f" I have no year for {_and([_label(s, None) for s in undated])}."
    return text


def _by_number(message: str, all_sources: List[Dict]) -> List[int]:
    known = {int(s["id"]) for s in all_sources}
    return sorted({int(n) for n in NUMBER.findall(message) if int(n) in known})


def _is_pointer(message: str, m: re.Match) -> bool:
    """An ordinal phrase points at a source when nothing follows that makes it a phrase about content."""
    after = message[m.end():]
    if m.group("count") or m.group("noun") or END.match(after):
        return True
    return bool(JOIN_NEXT.match(after)) or bool(JOIN_PREV.search(message[:m.start()]))


def _by_ordinal(phrases: List[re.Match], last: List[Dict]) -> Optional[List[int]]:
    if not last:
        return None
    ids = set()
    for m in phrases:
        picks = _picked(m.group("word"), _count(m.group("count")), last)
        if picks is None:
            return None
        ids.update(int(last[i]["id"]) for i in picks)
    return sorted(ids)


def _picked(word: str, count: int, last: List[Dict]) -> Optional[List[int]]:
    """Indexes into `last` that an ordinal phrase names, or None when it names more than `last` holds."""
    word = word.lower()
    n = len(last)
    pos = int(word[:-2]) if ORDINAL_DIGIT.fullmatch(word) else POSITION[word]
    if count > 1:
        if word not in ("first", "last") or count > n:
            return None
        return list(range(count)) if pos == 1 else list(range(n - count, n))
    if pos == -1:
        return [n - 1]
    return [pos - 1] if 1 <= pos <= n else None


def _count(word: Optional[str]) -> int:
    return {"two": 2, "three": 3}.get((word or "one").lower(), 1)


def _surname(authors: Optional[str]) -> str:
    return _fold(AUTHOR_SPLIT.split((authors or "").strip(), maxsplit=1)[0])


def _by_surname(message: str, all_sources: List[Dict]) -> Optional[List[int]]:
    """Ids of the sources whose first-author surname a capitalised word names; None when a word names two."""
    found = set()
    for m in CAPITAL.finditer(message):
        word = m.group()
        if not word[0].isupper():
            continue
        if not message[:m.start()].strip() and not ("'" in word or "’" in word or ET_AL.match(message, m.end())):
            continue  # a sentence starts with a capital
        hits = [int(s["id"]) for s in all_sources if _surname(s.get("authors")) == _fold(word)]
        if len(hits) > 1:
            return None
        found.update(hits)
    return sorted(found)


def _title_words(source: Dict) -> set:
    return {_fold(w) for w in WORD.findall(source.get("title") or "")}


def _by_title(message: str, all_sources: List[Dict]) -> List[int]:
    """Ids named by "the X one" or "the survey". Any mention that names no single source leaves the rule unused."""
    found = set()
    for m in TITLE_MENTION.finditer(message):
        word = _fold(m.group(1) or m.group(2))
        if word in EXCLUDED or ORDINAL_DIGIT.fullmatch(word):
            continue
        hits = {int(s["id"]) for s in all_sources if word in _title_words(s)}
        if len(hits) != 1:
            return []
        found |= hits
    return sorted(found)


def _year(source: Dict) -> Optional[str]:
    m = re.search(r"\d{4}", str(source.get("year") or ""))
    return m.group() if m else None


def _label(source: Dict, year: Optional[str]) -> str:
    name = f"[{source['id']}] {source.get('authors') or 'Unknown'}"
    return f"{name} ({year})" if year else name


def _and(items: List[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]
