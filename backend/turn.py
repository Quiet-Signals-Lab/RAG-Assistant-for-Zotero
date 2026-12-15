"""Reading a chat turn: what kind of request it is, and what to search the library for.

read() needs no model. It tells an instruction about the search ("search wider",
"more sources") from a question about the sources already discussed ("which of
these") from a request for an overview, and gives a message that carries no topic
of its own ("the research", "it") the conversation's topic. For such a message the
clerk may write the search phrase instead (backend/clerk_jobs.py, READ_TURN); the
kind is always decided here.

A reading is a dict: kind, topic, task, lens. The task is what the message asks for
(contrast the sources, find their gaps, ...) and the lens the passage roles it is about
(backend/roles.py); chat picks passages by those roles when there are any.
"""

import re
from typing import Any, Dict

from backend.desk import query_terms, stem

KINDS = ("question", "overview", "wider", "sources")
TASKS = ("answer", "overview", "contrast", "gaps", "new", "define")

# An instruction to search again, not a topic: searched as text it matched five unrelated papers (2026-12-10 session).
_WIDER = re.compile(
    r"\b(?:search|look|check|hunt)(?:ing)?\s+(?:\w+\s+){0,3}?(?:more widely|wider|further|again|more broadly|broader|elsewhere)\b"
    r"|\b(?:wider|broader|expand(?:ed)?|widen|broaden|extend)\s+(?:\w+\s+){0,2}?search\b"
    r"|\b(?:more|other|additional|further|another)\s+(?:\w+\s+)?(?:sources?|papers?|articles?|studies|references|results|works)\b"
    r"|\b(?:what|anything|something|nothing) else\b|\banything (?:more|further|similar)\b|\b(?:any|are there|there are) (?:more|others)\b"
    r"|\b(?:the )?rest of (?:my|the|them|those)\b|\b(?:whole|entire) library\b|\b(?:deeper|further|wider) (?:in|into|through) (?:my|the) library\b"
    r"|\bis that (?:all|everything|it)\b|\bthere (?:must|should|has to|have to) be more\b|\bexpect(?:ed)? more\b|\bthere are more\b"
    r"|\b(?:widen|broaden)\b|\bkeep going\b|\b(?:one more time|once more)\b|\b(?:give|show|get|find) me (?:some |a few )?more\b|^\W*more\b[\s,]*(?:please)?\W*$",
    re.I,
)
_NOUN = r"(?:sources?|papers?|articles?|studies|study|authors?|works?|ones?|datasets?|surveys?)"
_ORDINAL = r"(?:first|second|third|fourth|last|former|latter|other|earlier|earliest|oldest|newest|latest)"
_SOURCES = re.compile(
    rf"\b(?:these|those|the (?:two|three|four|five|{_ORDINAL}|above|same|cited))\s+(?:\w+\s+)?{_NOUN}\b"
    rf"|\bwhich (?:ones? )?of (?:the|these|those|them|your)\b|\bwhich (?:ones?|paper|study|article|source|author)\b|\bthe (?:former|latter)\b|\[\d+\]"
    rf"|\bthe {_ORDINAL} and (?:the )?{_ORDINAL}\b|\b(?:that|this) (?:paper|study|article|source|dataset|survey|author|one)\b"
    rf"|\bthe [\w-]+ (?:one|paper)\b|\b[\w-]+'s (?:one|paper)\b"
    rf"|\b(?:any|both|either|neither|each|all|some|none|one|two|most) of (?:these|those|them|the {_NOUN})\b|\bof (?:these|those)\b"
    rf"|\b(?:compare|contrast|between) (?:the )?(?:two|three|them|these|those)\b"
    rf"|\b{_NOUN} (?:that )?you (?:found|gave|listed|mentioned|showed|cited|returned)\b|\b(?:in|from|on) your list\b"
    r"|\bbetween them\b|\b(?:do|does|did) (?:they|the authors|either|both)\b",
    re.I,
)
_OVERVIEW = re.compile(
    r"\b(?:themes?|overview|state of|landscape|survey of|summar(?:y|ise|ize)|lay of the land|(?:big|broad|overall|general|whole) picture|rundown|"
    r"(?:main|key|central|major|leading|dominant) (?:approaches|findings|debates|ideas|strands|positions|themes|arguments|questions|"
    r"lines|theories|methods|techniques|trends|challenges|concepts|schools|perspectives|views|issues|directions)|"
    r"what (?:does|do) (?:my|the) (?:library|papers|sources|literature)(?: in my library)? say|literature on|"
    r"what(?:'s| is) known about|what do we know about|"
    r"across (?:the|my) (?:literature|library|papers))\b|^\W*(?:overall|broadly|in general)\b",
    re.I,
)
# Words that point back at the conversation instead of naming a topic.
_BACK = re.compile(
    r"\b(?:it|its|they|them|their|this|these|those|that|"
    r"the (?:research|field|literature|topic|subject|area|work|debate|approach|same)(?! (?:on|into|about|of|in|says?)\b))\b", re.I)
# Words that announce a topic of the message's own.
_SWITCH = re.compile(
    r"\b(?:unrelated|(?:different|another|new|separate) (?:topic|question|subject|note|thing)|chang(?:e|ing) (?:the )?(?:topic|subject)|"
    r"switching|moving on|separately|by the way|btw|what about|how about)\b", re.I)
_GENERIC = frozenset(stem(w) for w in """research current topic subject field literature study studies work source sources
    search new bring table wider widely broader broadly expand include run add added context see anything something
    else main key central recent more other further additional another look rest tell say said mention mentioned
    limitation limitations theme themes overview summary summarise summarize result results reference references
    earliest latest first second third last argue argues explain elaborate detail details example examples
    please thanks thank like want need give get know help try maybe think
    best better good worse worst far common typical different difference differences way ways use used uses using
    matter matters important problem problems issue issues downside downsides drawback drawbacks advantage advantages
    cheaper newer older oldest newest year published compare compared agree disagree one two three ones
    author authors dataset datasets survey list whole entire deeper check keep going time really actually
    much many well also even still yet ever often usually kind sort line lines back""".split())

# What a message asks the sources for. Where two match, the one the message says first is its task.
_TASK_WORDS = {task: re.compile(pattern, re.I) for task, pattern in {
    "contrast": r"\b(?:compar(?:e|es|ed|ing|ison|isons)|contrast(?:s|ed|ing)?|differ(?:s|ed|ing)?|differences?|versus|vs\.?|in common|similarit(?:y|ies)"
                r"|(?:dis)?agree(?:s|d|ment|ments)?|how (?:does|do|is|are)\b[^?.]{0,60}?\brelate(?:s|d)? (?:to|with))\b",
    "gaps": r"\b(?:limitations?|shortcomings?|weakness(?:es)?|drawbacks?|gaps?|future (?:work|research)|criticisms?|critiques?|unresolved|unsolved|unanswered"
            r"|(?:open|outstanding|remaining) (?:\w+ )?(?:problems?|questions?|issues?|challenges?)|what(?:'s| is) (?:missing|lacking)|further research)\b",
    "new": r"\b(?:anything|something) (?:new|novel)\b|\bwhat(?:'s| is| are) (?:the )?(?:new|novel)\b|\bnovel(?:ty)?\b|\bcontributions?\b"
           r"|\bbrings?\b[^?.]{0,40}?\bto the table\b|\bwhat (?:does|do|did)\b[^?.]{0,40}?\badd\b",
    "define": r"\bwhat (?:does|do|is|are)\b([^?.]{0,40}?)\bmeant?\b(?! for\b)|\bwhat is meant\b|\bdefin(?:e|es|ed|ing|ition|itions)\b|\bmeaning of\b",
}.items()}
# The roles a contrast can be on.
_LENS_WORDS = {role: re.compile(pattern, re.I) for role, pattern in {
    "definition": r"\bdefin\w+", "assumption": r"\bassum\w+|\bpresuppos\w+",
    "method": r"\bmethods?\b|\bmethodolog\w+|\bapproach(?:es)?\b", "data": r"\bdata(?:sets?)?\b|\bcorp(?:us|ora)\b",
    "finding": r"\bfindings?\b|\bresults?\b|\bconclusions?\b", "limitation": r"\blimitations?\b|\bshortcomings?\b"}.items()}
_POINTERS = frozenset(stem(w) for w in "paper papers article articles term terms".split())  # "these two papers", "in terms of"
_LENS_OF = {"gaps": ("limitation", "open"), "new": ("contribution",), "define": ("definition",)}


NEED = 3  # words of its own a later message needs to be a topic


def own_terms(message: str) -> list:
    """The message's content terms that could name a topic."""
    return [t for t in query_terms(message) if t not in _GENERIC]


def carries_topic(message: str) -> bool:
    """Whether a later message names a topic of its own, so it is searched as it stands and the
    conversation moves to it. With fewer words than that it is a follow-up and takes the
    conversation's topic: "how are submissions scored?" became the topic of the three turns after
    it, in place of the shared task it asked about (labelled turns, 2026-12-10)."""
    own = own_terms(message)
    if _BACK.search(message):
        return len(own) >= NEED + 1
    # an overview names what it is of, and "unrelated, but ..." says it is leaving
    return len(own) >= NEED or (len(own) >= 2 and bool(_SWITCH.search(message) or _OVERVIEW.search(message)))


# Two or three capitals: "AI", "ML", "EEG". Not "OK", which became part of a topic, nor a shouted "WHAT" (2026-12-15).
_ACRONYM = re.compile(r"(?!OK\b)[A-Z]{2,3}[.,;:!?)]*")


def bare(message: str, least: int = 2) -> str:
    """The message's topic words alone, in its own order and spelling, or the message when fewer than `least` are left.

    A request for an overview is searched this way: with "What are the central themes in the
    current … research" around the topic, the reranker put a paper on war reporting above the
    two that are about it (2026-12-10 session). An overview asks for `least=1`: searched whole, "What does my library
    say about learning?" scored below the floor although "learning" alone finds plenty (2026-12-14). Anywhere else a
    single word is too little to take as the topic of a conversation. A short acronym is a topic word whatever its
    length: "AI" was dropped from "cognitive effects of AI writing tools" (2026-12-15).
    """
    words = [w.strip(".,;:!?\"'()") for w in message.split() if own_terms(w) or _ACRONYM.fullmatch(w)]
    return " ".join(words) if len(words) >= least else message


def _task_and_lens(message: str, kind: str) -> tuple:
    found = [(m.start(), task, m.end()) for task, p in _TASK_WORDS.items() if (m := p.search(message))]
    if not found:
        return ("overview" if kind == "overview" else "answer"), ()
    _, task, end = min(found)
    if task != "contrast":
        return task, _LENS_OF[task]
    return task, tuple(role for role, p in _LENS_WORDS.items() if p.search(message, end))


def subject(message: str, topic: str = "") -> str:
    """What a request for a kind of passage is about: the message's words that are neither task, lens nor pointers
    to the sources, with the conversation's topic when they are too few to be a topic of their own.

    "what does interpretability mean" is about interpretability within the conversation's topic: searched by the topic
    alone, the two papers that define it ranked below the four that are read (labelled turns, 2026-12-14).
    "contrast these two papers in terms of their definitions and assumptions" counts as naming a topic of its own to
    carries_topic; with those words taken out it has none.
    """
    rest = message
    for p in (*_TASK_WORDS.values(), *_LENS_WORDS.values()):
        rest = p.sub(lambda m: f" {m.group(1) if p.groups and m.group(1) else ''} ", rest)  # "what does X mean" keeps X
    own = " ".join(w.strip(".,;:!?\"'()") for w in rest.split() if set(own_terms(w)) - _POINTERS)
    if not topic or carries_topic(rest):
        return own or message
    return f"{own} {topic}".strip()


def read(message: str, topic: str = "", has_sources: bool = False, kind: str = "") -> Dict[str, Any]:
    """The reading without a model. `topic` is the conversation's topic so far, "" on a first turn.

    `kind` is a model's reading of a message the rules left as a plain question (READ_KIND): the rest of the
    reading follows from it as if the rules had read it so. A "wider" with no topic to widen is not one.
    """
    message = " ".join((message or "").split())
    if topic and (kind == "wider" or (not kind and _WIDER.search(message))):
        # A message only the model read as a wider search names no topic: "I was hoping for more, could you look a
        # little harder through the library" made "hoping little harder" the conversation's topic (2026-12-15).
        rest = _WIDER.sub(" ", message) if _WIDER.search(message) else ""
        return {"kind": "wider", "topic": " ".join(rest.split()) if carries_topic(rest) else topic, "task": "answer", "lens": ()}
    if kind not in ("sources", "overview", "question"):
        kind = "sources" if has_sources and _SOURCES.search(message) else "overview" if _OVERVIEW.search(message) else "question"
    task, lens = _task_and_lens(message, kind)
    if topic and not carries_topic(message):
        # shortcut: the two are joined, not rewritten; READ_TURN writes one phrase when a model is there.
        return {"kind": kind, "topic": f"{message.rstrip('?.! ')} ({topic.rstrip('?.! ')})", "task": task, "lens": lens}
    return {"kind": kind, "topic": bare(message, 1) if kind == "overview" else message, "task": task, "lens": lens}


__all__ = ["KINDS", "TASKS", "bare", "carries_topic", "own_terms", "read", "subject"]
