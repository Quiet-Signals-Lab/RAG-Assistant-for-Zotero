"""The other spellings of a search's words: British and American forms, and a hyphenated prefix closed up.

Neither the keyword index, the embedder nor the reranker joins "de-anonymisation"
to "deanonymization". On the test library (2026-12-10) the first spelling put
the two papers on the topic at -0.05 and nowhere; the second at 7.1 and 4.7.
american() gives the form to rerank against, variants() the forms to search alongside it.
"""

import re
from typing import List, Optional, Tuple

_ENDINGS = "e|ed|es|ing|er|ers|ation|ations|able"
_ISE = re.compile(rf"^(\w{{3,}})is({_ENDINGS})$")
_IZE = re.compile(rf"^(\w{{3,}})iz({_ENDINGS})$")
_YSE = re.compile(r"^(\w{3,})ys(e|ed|es|ing|er|ers)$")
_YZE = re.compile(r"^(\w{3,})yz(e|ed|es|ing|er|ers)$")
# "-ise" words that are not "-ize" verbs, by the part before the ending.
_NOT_IZE = ("precis", "promis", "exercis", "surpris", "premis", "expertis", "concis", "franchis", "compromis",
            "enterpris", "disguis", "supervis", "improvis", "compris", "advertis", "merchandis", "paradis", "televis",
            "treatis", "practis", "revis", "devis", "advis", "demis", "prais", "apprais", "despis", "chastis", "excis",
            "incis", "cruis", "bruis", "liais", "surmis", "appris", "malais")
_PAIRS = (  # British, American
    ("behaviour", "behavior"), ("colour", "color"), ("favour", "favor"), ("labour", "labor"), ("neighbour", "neighbor"),
    ("flavour", "flavor"), ("honour", "honor"), ("humour", "humor"), ("tumour", "tumor"), ("centre", "center"),
    ("fibre", "fiber"), ("metre", "meter"), ("theatre", "theater"), ("defence", "defense"), ("offence", "offense"),
    ("catalogue", "catalog"), ("dialogue", "dialog"), ("analogue", "analog"), ("programme", "program"),
    ("modelling", "modeling"), ("modelled", "modeled"), ("labelling", "labeling"), ("labelled", "labeled"),
    ("signalling", "signaling"), ("travelling", "traveling"), ("cancelled", "canceled"), ("grey", "gray"),
    ("ageing", "aging"), ("artefact", "artifact"), ("judgement", "judgment"), ("sceptic", "skeptic"),
)
_SUFFIX = r"(s|ed|ing|al|ally|ist|ists|hood|hoods|ful|able|ism|er|ers|ly)?$"
_PREFIXED = re.compile(r"^(de|re|pre|non|co|multi|cross|meta|semi|sub|inter|intra|anti|pseudo|micro|macro|post|counter|hyper|fine)"
                       r"-(\w{4,})$")


def _respelt(word: str) -> Optional[Tuple[str, bool]]:
    """The word in the other spelling, and whether that one is the American, when it has one."""
    if word.endswith("wise"):  # pairwise, stepwise, otherwise
        return None
    for pattern, other in ((_ISE, "iz"), (_IZE, "is"), (_YSE, "yz"), (_YZE, "ys")):
        m = pattern.match(word)
        stem = m.group(1) + word[len(m.group(1)):len(m.group(1)) + 2] if m else ""
        # "resize" and "capsize" are no one's "-ise"
        if m and not (other == "iz" and stem.endswith(_NOT_IZE)) and not (other == "is" and stem.endswith("siz")):
            return f"{m.group(1)}{other}{m.group(2)}", other in ("iz", "yz")
    for british, american in _PAIRS:
        for mine, theirs in ((british, american), (american, british)):
            m = re.match(rf"^{mine}{_SUFFIX}", word)
            if m:
                return theirs + (m.group(1) or ""), theirs == american
    return None


def _clean(word: str) -> str:
    return word.strip(".,;:!?\"'()[]").lower()


def american(query: str) -> str:
    """The query with its British spellings made American, the form the reranker was trained on:
    it scored the same two papers 4.3 and 3.4 for "de-anonymization" and -0.05 and nowhere for "de-anonymisation"."""
    def one(match: "re.Match") -> str:
        parts = match.group().lower().split("-")
        respelt = [r[0] if (r := _respelt(p)) and r[1] else p for p in parts]
        return "-".join(respelt) if respelt != parts else match.group()
    return re.sub(r"[\w-]+", one, query or "")


def variants(query: str) -> List[str]:
    """Other spellings of the query's words, lowercased, each once and none already in the query."""
    words = [_clean(w) for w in (query or "").split()]
    out: List[str] = []
    for word in words:
        parts = word.split("-")
        respelt = [r[0] if (r := _respelt(p)) else p for p in parts]
        forms = ["-".join(respelt)] if respelt != parts else []
        if _PREFIXED.match(word):  # "de-anonymisation" is also written "deanonymisation"
            forms += ["".join(parts), "".join(respelt)]
        out += [f for f in dict.fromkeys(forms) if f not in words and f not in out]
    return out


__all__ = ["american", "variants"]
