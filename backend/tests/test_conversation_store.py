from backend.conversation_store import ConversationStore


def test_oldest_sessions_are_forgotten_past_the_cap():
    store = ConversationStore()
    store.MAX_SESSIONS = 2
    for sid in ("a", "b", "c"):
        store.append_message(sid, "user", "hi")
    assert store.session_exists("b") and store.session_exists("c") and not store.session_exists("a")


def test_a_source_keeps_its_number_for_the_whole_session():
    store = ConversationStore()
    a = store.cite("s", ("A", 2020, "a.pdf"), {"title": "A", "year": 2020, "authors": "Ann", "pdf_path": "a.pdf"})
    b = store.cite("s", ("B", 2021, "b.pdf"), {"title": "B", "year": 2021, "authors": "Bo", "pdf_path": "b.pdf"})
    assert (a, b) == (1, 2)
    # Next turn: B again, then a new source. B is still [2]; the new one is [3], never [1].
    assert store.cite("s", ("B", 2021, "b.pdf"), {}) == 2
    assert store.cite("s", ("C", 2022, "c.pdf"), {"title": "C"}) == 3
    assert [s["id"] for s in store.cited_sources("s")] == [1, 2, 3]
    assert store.cited_sources("other") == []


def test_turn_message_names_the_scope_and_keys_earlier_sources():
    from backend.academic_prompts import AcademicPrompts

    snippets = [{"citation_id": 3, "title": "C", "authors": "Cy", "year": 2022, "page": 4, "snippet": "text"},
                {"citation_id": 3, "title": "C", "authors": "Cy", "year": 2022, "page": 9, "snippet": "more"}]
    earlier = [{"id": 1, "title": "A", "authors": "Ann", "year": 2020}]
    msg = AcademicPrompts.build_turn_message("why?", snippets, "the 2 items you chose", earlier)
    # Two passages of one source sit under one number.
    assert "[3] Cy (2022). C\n(p. 4) text\n(p. 9) more" in msg and msg.count("[3] Cy") == 1 and "from the 2 items you chose" in msg
    assert "[1] Ann (2020). A" in msg
    asked = AcademicPrompts.build_turn_message("why?", snippets, "your whole library", earlier_questions=["a", "b"])
    assert asked.startswith("Earlier questions in this conversation, for context only:\n1. a\n2. b\n\n---\n\nwhy?")
    assert "reference list" in AcademicPrompts.get_system_prompt().lower()
    assert AcademicPrompts.normalise_citations("so [1, 2] and [3,4] but [5] and [p. 6]") == "so [1][2] and [3][4] but [5] and [p. 6]"


def test_turn_message_shows_the_context_of_a_passage_when_there_is_one():
    from backend.academic_prompts import AcademicPrompts

    with_context = [{"citation_id": 1, "title": "A", "authors": "Ann", "year": 2020, "page": 2, "snippet": "mid", "context": "before mid after"}]
    without = [{"citation_id": 1, "title": "A", "authors": "Ann", "year": 2020, "page": 2, "snippet": "mid"}]
    assert "(p. 2) before mid after" in AcademicPrompts.build_turn_message("q?", with_context, "your whole library")
    assert "(p. 2) mid" in AcademicPrompts.build_turn_message("q?", without, "your whole library")


def test_a_conversation_keeps_its_topic_and_what_was_attached():
    store = ConversationStore()
    store.append_message("s", "user", "themes in privacy research")
    assert store.topic("s") == "themes in privacy research"  # restored after a restart: the first question stands in
    store.set_topic("s", "privacy research")
    assert store.topic("s") == "privacy research" and store.topic("other") == ""
    assert store.note_attached("s", ["1", "2"]) == ["1", "2"]
    assert store.note_attached("s", ["2", 3]) == ["3"]


def test_the_model_is_sent_the_last_exchange_and_the_older_questions():
    store = ConversationStore()
    for i in range(1, 4):
        store.append_message("s", "user", f"q{i}")
        store.append_message("s", "assistant", f"a{i}")
    messages, earlier = store.context_for_turn(store.get_messages("s"), max_chars=10_000)
    assert [m.role for m in messages] == ["system", "user", "assistant"]
    assert [m.content for m in messages[1:]] == ["q3", "a3"] and earlier == ["q1", "q2"]
    store.EARLIER_QUESTIONS = 1
    assert store.context_for_turn(store.get_messages("s"), max_chars=10_000)[1] == ["q2"]  # the most recent ones


def test_a_question_left_unanswered_is_an_older_question_not_half_an_exchange():
    store = ConversationStore()
    for role, text in (("user", "q1"), ("assistant", "a1"), ("user", "q2")):  # q2: the model failed
        store.append_message("s", role, text)
    messages, earlier = store.context_for_turn(store.get_messages("s"), max_chars=10_000)
    assert [m.content for m in messages[1:]] == ["q1", "a1"] and earlier == ["q2"]
    assert store.context_for_turn(store.get_messages("new"), max_chars=10_000)[1] == []


def test_an_answer_too_long_for_the_room_goes_with_its_question():
    store = ConversationStore()
    store.append_message("s", "user", "q1")
    store.append_message("s", "assistant", "a" * 500)
    messages, earlier = store.context_for_turn(store.get_messages("s"), max_chars=100)
    assert [m.role for m in messages] == ["system"] and earlier == ["q1"]


def test_the_system_prompt_is_short_and_its_rules_are_numbered_in_order():
    import re
    from backend.academic_prompts import AcademicPrompts
    prompt = AcademicPrompts.SYSTEM_PROMPT
    assert len(prompt.split()) < 300
    numbers = [int(n) for n in re.findall(r"^(\d+)\.", prompt, re.M)]
    assert numbers == list(range(1, len(numbers) + 1))


def test_the_system_prompt_leaves_the_task_to_the_closing_instruction():
    from backend.academic_prompts import AcademicPrompts
    assert "overview" not in AcademicPrompts.SYSTEM_PROMPT


def test_a_turn_message_ends_with_its_question_and_one_instruction_for_its_task():
    from backend.academic_prompts import AcademicPrompts
    snippets = [{"citation_id": 2, "title": "C", "authors": "Cy", "year": 2022, "page": 4, "snippet": "text"}]
    earlier = [{"id": 1, "title": "A", "authors": "Ann", "year": 2020}]
    ends = {}
    for task, lens in (("answer", ()), ("overview", ()), ("contrast", ("definition", "assumption")), ("contrast", ()),
                       ("gaps", ("limitation", "open")), ("new", ("contribution",)), ("define", ("definition",)), ("wider", ())):
        msg = AcademicPrompts.build_turn_message("what next?", snippets, "your whole library", earlier, earlier_questions=["before"],
                                                 task=task, lens=lens)
        parts = msg.split("\n\n---\n\n")
        # earlier questions, the question, the passages, the key to earlier sources, then the closing part
        assert [p.split("\n")[0][:9] for p in parts] == ["Earlier q", "what next", "Passages ", "Sources c", "The quest"]
        ends[(task, lens)] = parts[-1].splitlines()
    for lines in ends.values():
        assert lines[0] == "The question again: what next?" and lines[2] == 'Form: "<claim> [1]. <claim> [2][3]."' and len(lines) == 3
    assert ends[("answer", ())][1] == "Answer from these passages, and say which part of the question they leave open."
    assert ends[("overview", ())][1].startswith("Give the main themes")
    assert ends[("contrast", ("definition", "assumption"))][1].startswith("Say what each source holds on definitions and assumptions, then where they differ.")
    assert ends[("contrast", ())][1].startswith("Say what each source holds on the question,")
    assert ends[("gaps", ("limitation", "open"))][1].endswith("Add none of your own.")
    assert ends[("new", ("contribution",))][1] == "Say what each source adds that the others do not."
    assert ends[("define", ("definition",))][1] == "Give each source's own definition, quoted, with its page. If a source gives none, say that."
    assert ends[("wider", ())][1] == "Say what these sources add to what was said before."


def test_turn_message_says_what_was_searched_and_marks_new_sources():
    from backend.academic_prompts import AcademicPrompts

    snippets = [{"citation_id": 8, "title": "C", "authors": "Cy", "year": 2022, "page": 4, "snippet": "text", "new": True}]
    msg = AcademicPrompts.build_turn_message("do they add anything?", snippets, "the 3 items you chose",
                                             searched="LLM de-anonymisation", note="Sources marked (new) were just added.")
    assert msg.startswith("do they add anything?\n(Searched the library for: LLM de-anonymisation)")
    assert "[8] Cy (2022). C (new)" in msg and "They are excerpts. Sources marked (new) were just added." in msg


def test_the_last_answers_sources_are_kept_in_number_order():
    store = ConversationStore()
    for item in ("1", "2", "3"):
        store.cite("s", (item,), {"item_id": item, "title": item})
    store.set_last_sources("s", [3, 1, 3])
    assert [s["id"] for s in store.last_sources("s")] == [1, 3]
    assert store.last_sources("other") == []
    store.set_last_sources("other", [1])  # an unknown session is left alone
    assert store.last_sources("other") == []


def test_turn_message_says_which_sources_the_question_is_about():
    from backend.academic_prompts import AcademicPrompts

    snippets = [{"citation_id": 2, "title": "C", "authors": "Cy", "year": 2022, "page": 4, "snippet": "text"}]
    plain = AcademicPrompts.build_turn_message("why?", snippets, "your whole library")
    assert AcademicPrompts.build_turn_message("why?", snippets, "your whole library", about=None) == plain
    assert "This question is about" not in plain
    msg = AcademicPrompts.build_turn_message("why?", snippets, "your whole library", about=[2, 4])
    closing = msg.split("\n\n---\n\n")[-1].splitlines()
    assert closing[0] == "The question again: why?" and closing[1] == "This question is about [2] and [4]."
    assert closing[2:] == plain.split("\n\n---\n\n")[-1].splitlines()[1:]  # the instruction and form follow as before
    three = AcademicPrompts.build_turn_message("why?", snippets, "your whole library", about=[1, 2, 4])
    assert "This question is about [1], [2] and [4]." in three.splitlines()
