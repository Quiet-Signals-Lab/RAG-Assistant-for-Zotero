"""
The chat's prompts: one system prompt and one message shape for every turn.

A turn's message carries the reader's older questions, the question, the passages that
matched it (numbered with the session's citation numbers, and the part of the library they
came from), a one-line key to sources cited earlier in the conversation whose passages are
not in this turn, and last, in the lines a small model follows best, the question again with
one instruction for the task it asks (backend/turn.py). The answer takes the shape the
question needs, and references are the application's job, not the model's.
"""

import re
from typing import Dict, List, Optional, Sequence


class AcademicPrompts:
    SYSTEM_PROMPT = """You help a researcher see what their own Zotero library says about a question, so they can find and weigh sources. You work only from the passages in the messages. You do not explain topics from general knowledge, give advice, or write on the researcher's behalf.

Each message gives the passages that matched, grouped under their source and numbered [1], [2] and so on, and says what part of the library they come from. A number names one source for the whole conversation.

1. Every claim carries the number of the source it comes from, even when you name the author: "Ging et al. argue that ... [1]". Use only numbers that appear in the message. Give pages in words, (p. 12), never in brackets.
2. Say only what the passages say. They are excerpts, often cut mid-sentence: do not infer an author's conclusion from a fragment. Quote a short phrase, with its page, when the wording matters.
3. Say so plainly when the passages answer the question only partly or not at all; never fill the gap.
4. Leave out passages that do not bear on the question, silently.
5. When a passage reports another author's view, say so: "as [2] summarises Damasio". Such a work can be offered as a lead.
6. Where sources disagree, say so and cite each side.
7. Keep your own inference brief and mark it as yours: "taken together, these suggest".
8. Answer the latest message only, without repeating an earlier answer. Begin with the answer, in plain prose, as short as the question allows, in the language of the question. No headings and no reference list: the application shows the sources beside the answer."""

    # One instruction per task, read last. {on} is what a contrast is on.
    # The second clause of "answer" makes filler on about a third of answers, and was cut once: without it the model
    # stopped saying when its passages do not cover the question (answers judged "no": 12 of 138, against 5; 2026-12-15).
    INSTRUCTIONS = {
        "answer": "Answer from these passages, and say which part of the question they leave open.",
        "overview": "Give the main themes in what these passages say, each with its sources.",
        "contrast": "Say what each source holds on {on}, then where they differ. Keep each source's claims with its own number.",
        "gaps": "Give only the limitations and open problems the sources state themselves, each with its source. Add none of your own.",
        "new": "Say what each source adds that the others do not.",
        "define": "Give each source's own definition, quoted, with its page. If a source gives none, say that.",
        "wider": "Say what these sources add to what was said before.",
    }
    # Under attached papers nothing is dropped for matching badly, so the model is told when nothing matched.
    UNMATCHED = ("None of these passages matched the question closely. If they do not answer it, say that they do not cover it "
                 "and stop; do not answer from general knowledge.")
    # A neutral shape: no name or claim for a small model to copy into its answer.
    FORM = 'Form: "<claim> [1]. <claim> [2][3]."'
    _LENS_WORDS = {"definition": "definitions", "assumption": "assumptions", "contribution": "contributions", "limitation": "limitations",
                   "open": "open problems", "method": "methods", "data": "data", "finding": "findings"}

    @classmethod
    def get_system_prompt(cls, provider_id: Optional[str] = None) -> str:
        """The system prompt; `provider_id` is accepted for older callers and ignored."""
        return cls.SYSTEM_PROMPT

    @staticmethod
    def _source_line(s: Dict) -> str:
        bib = f"{s.get('authors') or 'Unknown'} ({s['year']})" if s.get("year") else (s.get("authors") or "Unknown")
        return f"{bib}. {s.get('title') or 'Untitled'}"

    @classmethod
    def build_turn_message(cls, question: str, snippets: List[Dict], scope: str, earlier_sources: Optional[List[Dict]] = None,
                           searched: str = "", note: str = "", earlier_questions: Optional[List[str]] = None,
                           task: str = "answer", lens: Sequence[str] = (), unmatched: bool = False,
                           about: Optional[List[int]] = None) -> str:
        """
        The user message for one turn.

        `snippets`: this turn's passages, each with citation_id, title, authors, year, page, snippet. A snippet may
        carry `context`, the passage with the text before and after it, which is what the model is shown.
        A turn with none is answered by the application, not the model (interface.chat).
        `scope`: where they come from, in words ("your whole library", "the 3 items you chose").
        `earlier_sources`: sources cited earlier in the session that have no passage in this turn,
        each with id, title, authors, year; listed so their numbers keep meaning something after
        the history is trimmed.
        `searched`: what the library was searched for, when that is not the question itself.
        `note`: one sentence about these passages ("from sources not used so far"); a snippet with
        `new` set has its source marked as just added.
        `earlier_questions`: the reader's older questions, whose answers are not sent again.
        `task`, `lens`: what the question asks for and the passage roles it is about (backend/turn.py),
        or "wider" for a wider search; they choose the instruction the message ends with.
        `unmatched`: no passage matched the question closely, but they are sent anyway (attached papers); the message says so.
        `about`: the numbers of the sources the question names ("the second one"); the message says so after the question.
        """
        parts = []
        if earlier_questions:
            parts.append("Earlier questions in this conversation, for context only:\n"
                         + "\n".join(f"{i}. {q}" for i, q in enumerate(earlier_questions, 1)))
        parts.append(question.strip() + (f"\n(Searched the library for: {searched})" if searched else ""))
        if snippets:
            # One heading per source, its passages beneath: the number names the source, not the passage.
            by_source: Dict = {}
            for s in snippets:
                by_source.setdefault(s.get("citation_id", "?"), (s, []))[1].append(s)
            blocks = []
            for cid, (first, group) in by_source.items():
                lines = [f"({'p. ' + str(s['page']) if s.get('page') else 'no page'}) {s.get('context') or s.get('snippet', '')}" for s in group]
                blocks.append(f"[{cid}] {cls._source_line(first)}{' (new)' if first.get('new') else ''}\n" + "\n".join(lines))
            parts.append(f"Passages that matched, from {scope}. They are excerpts.{' ' + note if note else ''}\n\n" + "\n\n".join(blocks))
        if earlier_sources:
            key = "\n".join(f"[{s['id']}] {cls._source_line(s)}" for s in earlier_sources)
            parts.append("Sources cited earlier in this conversation, for their numbers:\n" + key)
        words = [cls._LENS_WORDS[r] for r in lens]
        on = (", ".join(words[:-1]) + " and " + words[-1]) if len(words) > 1 else "".join(words) or "the question"
        instruction = cls.INSTRUCTIONS.get(task, cls.INSTRUCTIONS["answer"]).format(on=on)
        refs = [f"[{n}]" for n in about or []]
        named = (", ".join(refs[:-1]) + " and " + refs[-1]) if len(refs) > 1 else "".join(refs)
        closing = [f"The question again: {' '.join(question.split())}", *([f"This question is about {named}."] if refs else []),
                   instruction, *([cls.UNMATCHED] if unmatched else []), cls.FORM]
        parts.append("\n".join(closing))
        return "\n\n---\n\n".join(parts)

    @staticmethod
    def normalise_citations(text: str) -> str:
        """"[1, 2]" and "[1,2]" become "[1][2]": one number per bracket, as the interface links them."""
        return re.sub(r"\[(\d+(?:\s*,\s*\d+)+)\]", lambda m: "".join(f"[{n}]" for n in re.split(r"\s*,\s*", m.group(1))), text)

    @classmethod
    def build_session_title_prompt(cls, user_question: str, assistant_response: str) -> str:
        """Generate a concise title for a research session."""
        return f"""Generate a concise, descriptive title (3-8 words) for this research conversation.
Focus on the main topic or research question being explored.

**User Question:** {user_question[:300]}

**Assistant Response:** {assistant_response[:300]}

Requirements:
- 3-8 words maximum
- Capture the core research topic
- No quotes or punctuation
- Academic tone

**Title:**"""


class AcademicGenerationParams:
    """Generation presets: the answer, and the session title."""

    # 0.1: a quarter of cited sentences said more than their passage at 0.35 (judged answers, 2026-12-14).
    STANDARD = {"temperature": 0.1, "max_tokens": 2000, "top_p": 0.9, "top_k": 50}
    TITLE = {"temperature": 0.7, "max_tokens": 30, "top_p": 0.9, "top_k": 50}

    @classmethod
    def get_params(cls, mode: str = "standard") -> Dict:
        return cls.TITLE if mode == "title" else cls.STANDARD


__all__ = ["AcademicPrompts", "AcademicGenerationParams"]
