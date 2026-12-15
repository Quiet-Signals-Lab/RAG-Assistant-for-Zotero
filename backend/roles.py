"""The part a passage plays in its paper: a definition, an assumption, a contribution, a limitation, ...

Chat picks passages by role when a request is about one ("the limitations of these papers"),
because similarity to those words finds the limitations section of any paper, not of the ones asked about.
Roles are read by rules from the passage's heading and its sentences, when a turn needs them: nothing is stored.
"""

import re
from typing import Set

from backend.graph.jobs import section_aspect

ROLES = ("definition", "assumption", "contribution", "limitation", "open", "method", "data", "finding")

# A heading can name more than one ("Limitations and future work").
_HEADINGS = {
    "limitation": r"\blimitations?\b|\bshortcomings?\b|\bweakness(?:es)?\b|\bdrawbacks?\b|\bthreats to validity\b|\bcaveats\b",
    "open": r"\bfuture (?:work|research|directions?)\b|\bopen (?:problems?|questions?|issues?|challenges?)\b|\bfurther (?:work|research)\b",
    "contribution": r"\bcontributions?\b",
}
# Sentence cues. A limitation counts only as the paper's own, with a first-person or "this work" subject:
# "limitations of prior work" in a related-work passage is not one.
_CUES = {
    "definition": r"\b(?:is|are|was|were) defined (?:as|to be)\b|\bwe define\b|\brefers? to\b(?!\s+(?:the\s+)?(?:appendix|table|figure|fig\b|section|sec\b|eq))|\bby\b[^.]{1,60}?\bwe mean\b",
    "assumption": r"\bwe assume\b|\bassuming that\b|\bour assumptions?\b|\bpresuppos\w*|\bunder the assumption\b",
    "contribution": r"\bwe (?:propose|present|introduce)\b|\bour (?:main |key |primary )?contributions?\b"
                    r"|\bin this (?:paper|work|study|article),? we\b|\bthis (?:paper|work|study|article) (?:presents?|proposes?|introduces?)\b",
    "limitation": r"\ba limitation of (?:our|this|the present|the current)\b|\b(?:our|this) (?:\w+ )?(?:approach|method|model|system|study|work|analysis|paper)\b"
                  r"[^.]{0,40}?\b(?:cannot|does not|is limited|is unable|fails to)\b|\bwe (?:do not|did not|cannot|could not|were unable)\b",
    "open": r"\bfuture work\b|\bremains? (?:an )?open\b|\bopen (?:question|problem)s?\b|\bunresolved\b|\bunsolved\b|\bwe leave\b[^.]{0,80}?\bfor\b"
            r"|\bfurther (?:research|work|study) (?:is|are) (?:needed|required)\b",
}
_HEADINGS = {role: re.compile(p, re.I) for role, p in _HEADINGS.items()}
_CUES = {role: re.compile(p, re.I) for role, p in _CUES.items()}


def roles_of(text: str, section: str = "") -> Set[str]:
    """The roles a passage plays, from its heading and its sentences; empty for a plain passage."""
    found = {role for role, pattern in _HEADINGS.items() if pattern.search(section or "")}
    found |= {role for role, pattern in _CUES.items() if pattern.search(text or "")}
    aspect = section_aspect(section)
    if aspect in ROLES:  # method, data, finding; the heading "Introduction" gives the aspect "problem", which is no role here
        found.add(aspect)
    return found
