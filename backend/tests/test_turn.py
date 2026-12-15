"""Reading a chat turn (backend/turn.py) and the READ_TURN guard."""

import time

import pytest

from backend import clerk_jobs, turn
from backend.clerk import GuardFailure

TOPIC = "What are the central themes in the current LLM de-anonymisation research"


@pytest.mark.parametrize("message", [
    "Run a wider search of my library on this topic",
    "expand the search to include more sources",
    "Search my library more widely on this topic",  # the Search wider button
    "Are there other papers on this?",
    "anything else?",
])
def test_an_instruction_to_search_wider_keeps_the_topic(message):
    assert turn.read(message, TOPIC, has_sources=True) == {"kind": "wider", "topic": TOPIC, "task": "answer", "lens": ()}


@pytest.mark.parametrize("message", [  # wordings from the labelled turns (profile eval/turns.json, c01-c40)
    "is that all you have on this? seems thin",
    "can you look wider than that",
    "I'd expect more on this, can you check again more broadly",
    "keep going",
    "more please",
    "just give me more",
    "Widen the net, please",
    "is there anything more on this in my library?",
])
def test_an_indirect_request_for_more_is_a_wider_search(message):
    assert turn.read(message, TOPIC, has_sources=True) == {"kind": "wider", "topic": TOPIC, "task": "answer", "lens": ()}


@pytest.mark.parametrize("message", [
    "Which of the papers you found is the most recent?",
    "which of the two is newer",
    "of the papers you gave, which ones deal with memes?",
    "what year was the SHAP one published?",
    "do the first and second paper agree on that?",
    "compare the first and the third on data used",
    "are any of these using neural networks?",
    "what is the sample size in that study?",
])
def test_a_question_that_points_at_the_sources_is_about_them(message):
    assert turn.read(message, TOPIC, has_sources=True)["kind"] == "sources"


@pytest.mark.parametrize("message", [
    "I need the lay of the land on legal retrieval datasets - what's in my library?",
    "What is known about concept drift?",
    "Give me the big picture on multi-task learning",
    "Explain the main theories of affect in the library",
])
def test_other_ways_of_asking_for_an_overview(message):
    assert turn.read(message)["kind"] == "overview"


def test_a_short_follow_up_keeps_the_conversations_topic_and_a_new_subject_leaves_it():
    for follow_up in ("how are submissions scored?", "what's the best defence so far?", "Any downsides?", "is LoRA the same thing?"):
        assert not turn.carries_topic(follow_up) and "de-anonymisation" in turn.read(follow_up, TOPIC)["topic"]
    for new in ("unrelated, but how do aftershocks get forecast after an earthquake?", "what about protein folding?",
                "what are the main themes in research on Shakespeare's sonnets?",
                "what does the literature say about sign language recognition?"):
        assert turn.carries_topic(new) and "de-anonymisation" not in turn.read(new, TOPIC)["topic"]


def test_a_wider_search_that_names_its_own_topic_searches_for_that():
    out = turn.read("expand the search to include more sources on federated learning attacks", TOPIC)
    assert out["kind"] == "wider" and "federated learning attacks" in out["topic"] and "expand" not in out["topic"]


@pytest.mark.parametrize("message", [
    "What are the broader implications for privacy law?",  # "broader" without a search
    "Which papers say more about membership inference?",
])
def test_a_question_is_not_an_instruction(message):
    assert turn.read(message, TOPIC, has_sources=True)["kind"] == "question"


def test_nothing_is_wider_on_a_first_turn():
    assert turn.read("more papers on prompt injection attacks", "") == {
        "kind": "question", "topic": "more papers on prompt injection attacks", "task": "answer", "lens": ()}


def test_a_message_without_a_topic_of_its_own_takes_the_conversations():
    out = turn.read("What are some current limitations of the research", TOPIC)
    assert out["kind"] == "question" and out["topic"].startswith("What are some current limitations") and "de-anonymisation" in out["topic"]
    assert turn.read("How does BERT handle contextual embeddings?", TOPIC)["topic"] == "How does BERT handle contextual embeddings?"


def test_sources_and_overview():
    assert turn.read("Which of these is the earliest, and what does it argue?", TOPIC, has_sources=True)["kind"] == "sources"
    assert turn.read("Which of these is the earliest?", TOPIC, has_sources=False)["kind"] == "question"
    assert turn.read(TOPIC) == {"kind": "overview", "topic": "LLM de-anonymisation", "task": "overview", "lens": ()}
    assert turn.read("overview please")["topic"] == "overview please"  # nothing left to search for: the message stands


def test_an_overview_of_one_topic_word_is_searched_by_that_word():
    # searched whole, "What does my library say about learning?" scored below the floor (2026-12-14)
    assert turn.read("What does my library say about learning?")["topic"] == "learning"
    assert turn.read("what does my library say about learning?", "", True)["topic"] == "learning"
    assert turn.read("What does my library say about learning?", "online forums")["topic"].startswith("What does my library say")
    # a question is searched whole whatever it holds, and anywhere else one word is not taken as a topic
    assert turn.read("how is learning measured?")["topic"] == "how is learning measured?"
    assert turn.bare("What does my library say about learning?") == "What does my library say about learning?"
    assert turn.bare("What does my library say about learning?", 1) == "learning"
    assert turn.read("What does Staab report about attribute inference accuracy?")["kind"] == "question"


def data(message, has_sources=True):
    return clerk_jobs.read_turn_input(message, TOPIC, [TOPIC], has_sources)


def test_the_model_is_asked_only_for_a_topic_the_message_lacks():
    assert clerk_jobs.READ_TURN.skip(data("expand the search to include more sources"))
    assert clerk_jobs.READ_TURN.skip(data("How does BERT handle contextual embeddings?"))
    assert not clerk_jobs.READ_TURN.skip(data("What are some current limitations of the research"))


def test_the_guard_takes_a_topic_made_of_the_conversations_words_and_keeps_the_rules_kind():
    d = data("Which of these is the earliest, and what does it argue?")
    out = clerk_jobs.READ_TURN.guard({"topic": "earliest LLM de-anonymisation research"}, d)
    assert out == {"kind": "sources", "topic": "earliest LLM de-anonymisation research", "task": "answer", "lens": ()}


def test_the_guard_refuses_invented_words_and_a_topic_that_drops_the_conversations():
    d = data("What are some current limitations of the research")
    for topic in ("limitations of differential privacy", "current limitations of the research", ""):
        with pytest.raises(GuardFailure):
            clerk_jobs.READ_TURN.guard({"topic": topic}, d)
    assert clerk_jobs.READ_TURN.fallback(d)["topic"].endswith("de-anonymisation research)")


# --- the task a message asks for, and the lens it looks through --------------------

@pytest.mark.parametrize("task, message", [
    ("contrast", "contrast these two papers in terms of their definitions and assumptions"),
    ("contrast", "How does Smith's approach compare with Lee's?"),
    ("contrast", "what are the differences between BERT and GPT"),
    ("contrast", "UMAP vs t-SNE for visualisation"),
    ("contrast", "do the authors agree or disagree about attribution?"),
    ("contrast", "what do they have in common?"),
    ("contrast", "how does it relate to t-SNE?"),
    ("contrast", "where do the two papers differ"),
    ("gaps", "What are some current limitations of the research"),
    ("gaps", "key unresolved problems in these papers"),
    ("gaps", "what gaps remain in this literature"),
    ("gaps", "any open questions left?"),
    ("gaps", "what future work do they suggest"),
    ("gaps", "what are the main weaknesses of this approach"),
    ("gaps", "what is missing from these studies?"),
    ("gaps", "what criticisms have been made of the method"),
    ("new", "see if they bring anything new to the table"),
    ("new", "do any of them bring something new to the table?"),
    ("new", "what is new in these papers"),
    ("new", "what does the second paper add?"),
    ("new", "what are the main contributions of this work"),
    ("new", "is anything novel here"),
    ("define", "what does perplexity mean here?"),
    ("define", "what is meant by de-anonymisation in these papers"),
    ("define", "how do they define attribution?"),
    ("define", "give me the definition of k-anonymity"),
    ("define", "define stylometry"),
    ("define", "what is the meaning of fairness in this setting"),
    ("answer", "How do riders organise without a union?"),
    ("answer", "which of the two is newer"),
    ("answer", "what do these results mean for policy?"),
    ("answer", "Run a wider search of my library on this topic"),
    ("answer", "how are submissions scored?"),
])
def test_the_task_is_read_from_the_wording(task, message):
    assert turn.read(message, TOPIC, has_sources=True)["task"] == task


def test_an_overview_is_its_own_task_and_the_earlier_wording_wins():
    assert turn.read(TOPIC)["task"] == "overview"
    assert turn.read("what are the main themes in the literature on memes")["task"] == "overview"
    assert turn.read("compare the definitions of fairness, and say what is missing", TOPIC)["task"] == "contrast"
    assert turn.read("what is missing, and how do the definitions compare", TOPIC)["task"] == "gaps"
    assert turn.read("expand the search for limitations of attribution attacks", TOPIC)["task"] == "answer"  # a wider turn keeps the answer


def test_the_lens_is_the_roles_the_request_is_about():
    read = lambda m: turn.read(m, TOPIC, has_sources=True)["lens"]
    assert read("what does perplexity mean here?") == ("definition",)
    assert read("What are some current limitations of the research") == ("limitation", "open")
    assert read("do any of them bring anything new to the table?") == ("contribution",)
    assert read("contrast these two papers in terms of their definitions and assumptions") == ("definition", "assumption")
    assert read("compare them on methods, data and findings") == ("method", "data", "finding")
    assert read("how do the two differ in their limitations") == ("limitation",)
    assert read("how does it compare with t-SNE?") == ()  # names no role
    assert read("How do riders organise without a union?") == ()
    assert turn.read(TOPIC)["lens"] == ()


def test_a_request_is_about_its_topic_not_its_task_words():
    # "contrast ... definitions and assumptions" has four content words and so counts as a topic of its own
    # to carries_topic; with the task and lens words taken out it has none, and the conversation's topic is kept.
    message = "contrast these two papers in terms of their definitions and assumptions"
    assert turn.carries_topic(message)
    assert turn.subject(message, TOPIC) == TOPIC
    assert turn.subject("What are some current limitations of the research", TOPIC) == TOPIC
    assert turn.subject("limitations of federated learning attacks on image classifiers", TOPIC) == "federated learning attacks image classifiers"
    # a word of its own that is too few to be a topic is searched within the conversation's
    assert turn.subject("what does interpretability even mean", "black-box models") == "interpretability black-box models"
    assert turn.subject("what does k-anonymity mean in the context of location privacy", TOPIC) == "k-anonymity location privacy"
    assert "UMAP" in turn.subject("limitations of UMAP", "")  # a first turn has no other topic to take


# --- READ_KIND: a model reads the kind of a message the rules left as a plain question ----------------

@pytest.mark.parametrize("message, kind, expected", [
    ("tell me where the field stands on federated learning attacks", "overview",
     {"kind": "overview", "topic": turn.bare("tell me where the field stands on federated learning attacks"), "task": "overview", "lens": ()}),
    ("it seems thin", "wider", {"kind": "wider", "topic": TOPIC, "task": "answer", "lens": ()}),
    ("what was evaluated?", "sources", {"kind": "sources", "topic": f"what was evaluated ({TOPIC})", "task": "answer", "lens": ()}),
    ("what was evaluated?", "question", {"kind": "question", "topic": f"what was evaluated ({TOPIC})", "task": "answer", "lens": ()}),
])
def test_a_kind_given_by_a_model_leaves_the_rest_of_the_reading_as_the_rules_would_have_it(message, kind, expected):
    assert turn.read(message, TOPIC, True)["kind"] == "question"  # the rules fell through
    assert turn.read(message, TOPIC, True, kind=kind) == expected


def test_a_wider_reading_of_a_message_with_no_topic_of_its_own_takes_the_conversations():
    out = turn.read("it seems thin", TOPIC, True, kind="wider")
    assert out == {"kind": "wider", "topic": TOPIC, "task": "answer", "lens": ()}


def test_a_wider_kind_is_not_taken_when_there_is_nothing_to_widen():
    assert turn.read("it seems thin", "", False, kind="wider") == turn.read("it seems thin", "", False)


def test_a_given_kind_keeps_the_task_the_wording_asks_for():
    out = turn.read("what are the limitations", TOPIC, True, kind="overview")
    assert out["kind"] == "overview" and out["task"] == "gaps" and out["lens"] == ("limitation", "open")


class _Manager:
    """A provider manager that replies with the queued strings, or fails."""
    active_provider_id = "ollama"

    def __init__(self, *replies, error=None, delay=0.0):
        self.replies, self.error, self.delay, self.sent = list(replies), error, delay, []

    def get_active_model(self):
        return "qwen3:4b-instruct-2507-q4_K_M"

    def get_active_provider(self):
        return type("P", (), {"requires_api_key": False})()

    def chat(self, messages, **kwargs):
        self.sent.append(messages)
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return type("R", (), {"content": self.replies.pop(0)})()


def _kind(reply, topic="LLM de-anonymisation", has_sources=True, **manager):
    from backend.clerk import Clerk
    result = Clerk(_Manager(*reply, **manager)).run(clerk_jobs.READ_KIND, {"message": "and then?", "topic": topic, "has_sources": has_sources})
    return result.value, result.reason


def test_read_kind_takes_question_overview_and_wider():
    for kind in ("question", "overview", "wider"):
        assert _kind(['{"kind": "%s"}' % kind]) == (kind, "")


def test_read_kind_refuses_a_wider_without_a_topic_and_sources_always():
    assert _kind(['{"kind": "wider"}'], topic="")[0] == "question" and _kind(['{"kind": "wider"}'], topic="")[1].startswith("guard")
    assert _kind(['{"kind": "sources"}'], has_sources=False) == ("question", "guard: the rules read a question about the papers already shown, never the model")
    assert _kind(['{"kind": "sources"}'], has_sources=True)[0] == "question"  # even when papers have been shown
    assert _kind(['{"kind": "overview"}'], topic="", has_sources=False)[0] == "overview"


def test_read_kind_falls_back_to_the_rules_kind_on_a_word_that_is_not_one_of_the_four_a_timeout_or_an_error():
    assert _kind(['{"kind": "banana"}', '{"kind": "banana"}'])== ("question", "malformed")
    assert _kind(["question", "question"])[1] == "malformed"  # a bare word is not the JSON the clerk asks for
    assert _kind([], error=RuntimeError("server down"))[1].startswith("provider_error")
    from backend.clerk import Clerk
    slow = Clerk(_Manager('{"kind": "overview"}', delay=0.5))
    assert slow.run(clerk_jobs.READ_KIND, {"message": "m", "topic": "t", "has_sources": False}, timeout=0.05).reason == "timeout"
    assert Clerk(None).run(clerk_jobs.READ_KIND, {"message": "m", "topic": "t", "has_sources": False}).reason == "no_model"


def test_read_kind_sends_the_frozen_prompt_with_the_state_filled_in():
    manager = _Manager('{"kind": "question"}')
    from backend.clerk import Clerk
    Clerk(manager).run(clerk_jobs.READ_KIND, {"message": "and then?", "topic": "", "has_sources": False})
    prompt = manager.sent[0][1].content
    assert prompt.startswith("You sort one message from a chat with a person's research library") and "Topic of the chat so far: (none yet)" in prompt
    assert "Papers already shown in this chat: no\nMessage: and then?\n" in prompt


class _Clerk:
    """Stands in for the chat's clerk: READ_KIND says `kind`, READ_TURN keeps the rules' reading."""

    def __init__(self, kind):
        self.kind, self.asked = kind, []

    def run(self, job, data, timeout=None):
        self.asked.append((job.name, data))
        return type("R", (), {"value": self.kind if job is clerk_jobs.READ_KIND else data["rules"]})()


def _bot(kind):
    from backend.interface import ZoteroChatbot
    bot = ZoteroChatbot.__new__(ZoteroChatbot)
    bot.chat_clerk = _Clerk(kind)
    return bot


@pytest.mark.parametrize("message", [
    "Run a wider search of my library on this topic",   # a rule matched: wider
    "which of the two is newer",                       # sources
    "what is known about federated learning",          # overview
])
def test_the_kind_is_asked_only_when_the_rules_fell_through_to_a_question(message):
    bot = _bot("question")
    reading = bot._read_turn(message, TOPIC, [], True)
    assert [name for name, _ in bot.chat_clerk.asked] == ["read_turn"]
    assert reading["kind"] == turn.read(message, TOPIC, True)["kind"] != "question"


def test_a_message_that_fell_through_is_asked_and_the_answer_decides_the_reading():
    message = "federated learning attacks, where does it stand"
    for kind in ("overview", "wider"):
        bot = _bot(kind)
        reading = bot._read_turn(message, TOPIC, [], True)
        assert [name for name, _ in bot.chat_clerk.asked][0] == "read_kind"
        assert reading == turn.read(message, TOPIC, True, kind=kind)
    bot = _bot("question")
    assert bot._read_turn(message, TOPIC, [], True) == turn.read(message, TOPIC, True)


def test_without_a_model_the_reading_is_the_rules():
    from backend.clerk import Clerk
    bot = _bot("overview")
    bot.chat_clerk = Clerk(None)
    for message, topic in (("how does it compare with t-SNE?", TOPIC), ("tell me about UMAP", ""), ("what are the open problems", TOPIC)):
        assert bot._read_turn(message, topic, [], True) == turn.read(message, topic, True)


@pytest.mark.parametrize("message", [
    "Hi! I'm starting a lit review on cognitive effects of AI writing tools. what does my library have?",
    "what does my library say about AI?",
])
def test_a_short_acronym_stays_in_the_topic_words(message):
    assert "AI" in turn.bare(message, 1).split()


def test_ok_and_shouted_words_are_not_acronyms():
    assert "OK" not in turn.bare("OK, how do students use ChatGPT for essays and does it harm them").split()
    assert "WHAT" not in turn.bare("WHAT does the library say about transformers and attention").split()


def test_a_wider_search_only_the_model_read_keeps_the_conversations_topic():
    message = "I was hoping for more, could you look a little harder through the library"
    assert turn.read(message, "cognitive effects AI writing tools", kind="wider")["topic"] == "cognitive effects AI writing tools"
