"""The two clerk jobs behind Connections' labelled links (docs/DESK_CLERK.md).

Each only chooses a value from a short list: which part of a paper a passage is
about, and which of a paper's passages best states that part. Nothing a model
writes is shown, and each job's fallback needs no model: the passage's own heading.
"""

import re
from typing import Any, Callable, Dict, List, Optional, Sequence

from backend.clerk import Clerk, GuardFailure, Job, Result
from backend.graph.answers import AnswerCache
from backend.graph.things import KIND_OF_CANDIDATES, MENTIONS_PER_PASSAGE, SAME_SET, candidate_phrases, sentence_of, wording

ASPECTS = ("problem", "method", "data", "finding")
ASPECT_VALUES = ASPECTS + ("none",)
PICK_CANDIDATES = 5

_HEADINGS = {
    "method": r"\bmaterials and methods\b|\bmethods?\b|\bmethodology\b|\bapproach\b|\bexperimental setup\b|\bprocedures?\b|\bmodels?\b|\barchitecture\b|\bimplementation\b|\bstudy design\b",
    "data": r"\bdata(?:sets?)?\b|\bcorp(?:us|ora)\b|\bmaterials\b|\bsources\b|\barchives?\b|\bparticipants\b|\bsamples?\b",
    "finding": r"\bresults?\b|\bfindings\b|\bdiscussion\b|\bconclusions?\b|\bevaluation\b",
    "problem": r"\bintroduction\b|\bmotivation\b|\bproblem\b|\bresearch questions?\b|\bobjectives?\b|\baims?\b",
}
_NUMBERING = re.compile(r"^[\dIVXivx.]+\s+")


def section_aspect(section: str) -> Optional[str]:
    """The aspect a heading names; when it names two ("Data and methods"), the one it names first."""
    heading = _NUMBERING.sub("", (section or "").strip()).lower()
    found = [(m.start(), i, aspect) for i, (aspect, pattern) in enumerate(_HEADINGS.items()) if (m := re.search(pattern, heading))]
    return min(found)[2] if found else None


def _clip(text: str, n: int) -> str:
    return " ".join((text or "").split())[:n]


def passage_aspect_input(text: str, section: str) -> Dict[str, str]:
    return {"text": _clip(text, 1500), "section": _clip(section, 80)}


def pick_input(aspect: str, candidates: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"aspect": aspect, "passages": [{"text": _clip(c["text"], 700), "section": _clip(c.get("section", ""), 80)}
                                           for c in candidates[:PICK_CANDIDATES]]}


def _aspect_prompt(d: Dict[str, Any]) -> str:
    heading = f' (under the heading "{d["section"]}")' if d["section"] else ""
    return f"""Which part of a research paper is this passage{heading} mainly about?

"{d['text']}"

- problem: the question, gap or task the work sets out to address
- method: how the work was done: the approach, model, procedure or analysis
- data: what was studied: the data, corpus, sources, participants or materials
- finding: what the work found: its results or conclusions
- none: none of these, such as other people's work, definitions, or an outline of the paper"""


def _aspect_guard(out: Dict[str, Any], d: Dict[str, Any]) -> str:
    if out.get("aspect") not in ASPECT_VALUES:
        raise GuardFailure("not one of the listed parts")
    return out["aspect"]


PASSAGE_ASPECT = Job(
    name="passage_aspect",
    prompt=_aspect_prompt,
    schema={"type": "object", "additionalProperties": False, "required": ["aspect"],
            "properties": {"aspect": {"type": "string", "enum": list(ASPECT_VALUES)}}},
    guard=_aspect_guard,
    fallback=lambda d: section_aspect(d["section"]) or "none",
    max_tokens=20,
    timeout=20.0,
)

_ASPECT_WORDS = {"problem": "problem or research question", "method": "method", "data": "data or sources", "finding": "main finding"}


def _pick_prompt(d: Dict[str, Any]) -> str:
    listed = "\n".join(f"{i}. " + (f"[{p['section']}] " if p["section"] else "") + p["text"] for i, p in enumerate(d["passages"], 1))
    return f"""These passages come from one research paper. Which one best states the paper's {_ASPECT_WORDS[d['aspect']]}?

{listed}

Answer with the passage's number, or 0 if none of them states it."""


def _pick_guard(out: Dict[str, Any], d: Dict[str, Any]) -> int:
    n = out.get("passage")
    if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= len(d["passages"]):
        raise GuardFailure("not a listed passage")
    return n


def _pick_fallback(d: Dict[str, Any]) -> int:
    return next((i for i, p in enumerate(d["passages"], 1) if section_aspect(p["section"]) == d["aspect"]), 0)


PICK_ASPECT_PASSAGE = Job(
    name="pick_aspect_passage",
    prompt=_pick_prompt,
    schema=lambda d: {"type": "object", "additionalProperties": False, "required": ["passage"],
                      "properties": {"passage": {"type": "integer", "enum": list(range(len(d["passages"]) + 1))}}},
    guard=_pick_guard,
    fallback=_pick_fallback,
    max_tokens=20,
    timeout=30.0,
    skip=lambda d: "" if d["passages"] else "no passages",
)


# ---------------------------------------------------------------------- #
# Shared things: four jobs that choose among numbered phrases and passages #
# ---------------------------------------------------------------------- #

THING_KINDS = ("method", "problem", "dataset", "measure", "software", "source", "person", "place", "period")
ROLES = ("uses", "compares", "mentions")
_KIND_WORDS = {"method": "a technique or approach", "problem": "a task or question studied", "dataset": "a named collection of data",
               "measure": "a metric or variable", "software": "a program or library",
               "source": "an archive, collection or primary source", "person": "a person studied", "place": "a place",
               "period": "a period of time"}


def _ids(n: int) -> List[int]:
    return list(range(1, n + 1)) or [0]  # an empty enum is not a valid schema; such a job is skipped


def pick_mentions_input(passage: str, kinds: Sequence[str]) -> Dict[str, Any]:
    passage = _clip(passage, 1500)
    return {"passage": passage, "candidates": candidate_phrases(passage), "kinds": list(kinds)}


def _pick_mentions_prompt(d: Dict[str, Any]) -> str:
    kinds = " or ".join(f"{k} ({_KIND_WORDS[k]})" for k in d["kinds"])
    listed = "\n".join(f"{i}. {c}" for i, c in enumerate(d["candidates"], 1))
    return f"""Which of these numbered phrases from the passage name a {kinds}? For each one that does, give its number, its kind, and whether the passage uses it, compares against it, or only mentions it. Leave out the others.

Passage: "{d['passage']}"

{listed}"""


def _pick_mentions_schema(d: Dict[str, Any]) -> Dict[str, Any]:
    item = {"type": "object", "additionalProperties": False, "required": ["n", "kind", "role"],
            "properties": {"n": {"type": "integer", "enum": _ids(len(d["candidates"]))},
                           "kind": {"type": "string", "enum": list(d["kinds"])},
                           "role": {"type": "string", "enum": list(ROLES)}}}
    return {"type": "object", "additionalProperties": False, "required": ["mentions"],
            "properties": {"mentions": {"type": "array", "maxItems": MENTIONS_PER_PASSAGE, "items": item}}}


def _pick_mentions_guard(out: Dict[str, Any], d: Dict[str, Any]) -> List[Dict[str, str]]:
    seen, picked = set(), []
    for m in out.get("mentions") or []:
        n = m.get("n") if isinstance(m, dict) else None
        if (not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= len(d["candidates"])
                or m.get("kind") not in d["kinds"] or m.get("role") not in ROLES):
            raise GuardFailure("not a listed phrase, kind or role")
        if n not in seen:
            seen.add(n)
            picked.append({"surface": d["candidates"][n - 1], "kind": m["kind"], "role": m["role"]})
    return picked


PICK_MENTIONS = Job(
    name="pick_mentions",
    prompt=_pick_mentions_prompt,
    schema=_pick_mentions_schema,
    guard=_pick_mentions_guard,
    fallback=lambda d: [],
    max_tokens=160,
    timeout=20.0,
    skip=lambda d: "" if d["candidates"] else "no candidate phrases",
)


def describe_mention_input(phrase: str, passage: str) -> Dict[str, Any]:
    passage = _clip(passage, 1500)
    at = passage.lower().find(phrase.lower())
    return {"phrase": phrase, "sentence": sentence_of(passage, max(at, 0)), "passage": passage}


def _describe_prompt(d: Dict[str, Any]) -> str:
    return f"""In one line of at most 20 words, say what "{d['phrase']}" means in this passage. Use the passage's own words where you can.

Passage: "{d['passage']}\""""


def _describe_guard(out: Dict[str, Any], d: Dict[str, Any]) -> str:
    line = next((x.strip() for x in str(out.get("line") or "").splitlines() if x.strip()), "")
    if not line or len(line.split()) > 25:
        raise GuardFailure("empty or too long")
    return line


DESCRIBE_MENTION = Job(
    name="describe_mention",
    prompt=_describe_prompt,
    schema={"type": "object", "additionalProperties": False, "required": ["line"],
            "properties": {"line": {"type": "string", "maxLength": 200}}},
    guard=_describe_guard,
    fallback=lambda d: d["sentence"],
    max_tokens=60,
    timeout=15.0,
)


def _mention(m: Dict[str, Any]) -> Dict[str, str]:
    return {"surface": m["surface"], "passage": _clip(m["passage"], 500)}


def same_thing_input(kind: str, anchor: Dict[str, Any], others: List[Dict[str, Any]]) -> Dict[str, Any]:
    if len(others) > SAME_SET - 1:
        raise ValueError(f"at most {SAME_SET - 1} other passages")
    return {"kind": kind, "anchor": {**_mention(anchor), "wording": wording(anchor["surface"])},
            "others": [{"id": i, **_mention(o)} for i, o in enumerate(others, 1)]}


def _same_prompt(d: Dict[str, Any]) -> str:
    a, kind = d["anchor"], d["kind"]
    listed = "\n".join(f'{o["id"]}. "{o["surface"]}": {o["passage"]}' for o in d["others"])
    return f"""The first passage names a {kind}: "{a['surface']}". Which of the numbered passages name the same {kind}, not just a similar or related one?

First passage: {a['passage']}

{listed}"""


def _same_guard(out: Dict[str, Any], d: Dict[str, Any]) -> List[int]:
    ids = out.get("same")
    if not isinstance(ids, list) or any(not isinstance(i, int) or isinstance(i, bool) or not 1 <= i <= len(d["others"]) for i in ids):
        raise GuardFailure("not listed passages")
    return sorted(set(ids))


SAME_THING = Job(
    name="same_thing",
    prompt=_same_prompt,
    schema=lambda d: {"type": "object", "additionalProperties": False, "required": ["same"],
                      "properties": {"same": {"type": "array", "maxItems": len(d["others"]),
                                              "items": {"type": "integer", "enum": _ids(len(d["others"]))}}}},
    guard=_same_guard,
    fallback=lambda d: [o["id"] for o in d["others"] if wording(o["surface"]) == d["anchor"]["wording"]],
    max_tokens=60,
    timeout=20.0,
    skip=lambda d: "" if d["others"] else "no other passages",
)


def kind_of_input(kind: str, mention: Dict[str, Any], candidates: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"kind": kind, "mention": _mention(mention),
            "candidates": [{"id": i, **_mention(c)} for i, c in enumerate(candidates[:KIND_OF_CANDIDATES], 1)]}


def _kind_of_prompt(d: Dict[str, Any]) -> str:
    listed = "\n".join(f'{c["id"]}. "{c["surface"]}": {c["passage"]}' for c in d["candidates"])
    return f"""Is "{d['mention']['surface']}" a kind of one of these? Give its number, or 0 if it is a kind of none of them.

"{d['mention']['surface']}": {d['mention']['passage']}

{listed}"""


def _kind_of_guard(out: Dict[str, Any], d: Dict[str, Any]) -> int:
    n = out.get("broader")
    if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= len(d["candidates"]):
        raise GuardFailure("not a listed passage")
    return n


KIND_OF = Job(
    name="kind_of",
    prompt=_kind_of_prompt,
    schema=lambda d: {"type": "object", "additionalProperties": False, "required": ["broader"],
                      "properties": {"broader": {"type": "integer", "enum": list(range(len(d["candidates"]) + 1))}}},
    guard=_kind_of_guard,
    fallback=lambda d: 0,
    max_tokens=40,
    timeout=15.0,
    skip=lambda d: "" if d["candidates"] else "no candidates",
)


def ask(clerk: Clerk, cache: Optional[AnswerCache], job: Job, data: Dict[str, Any], wait: Optional[Callable[[], None]] = None) -> Result:
    """Run a job, reusing an answer kept from an earlier build; only model answers are kept."""
    if clerk.available() and cache is not None:
        model = clerk.model()
        kept = cache.get(job.name, model, data)
        if kept is not None:  # no job's value is ever None
            return Result(kept, "model", "kept", 0, model)
    if wait and clerk.available() and not (job.skip and job.skip(data)):
        wait()
    result = clerk.run(job, data)
    if result.source == "model" and cache is not None:
        cache.put(job.name, result.model, data, result.value)
    return result
