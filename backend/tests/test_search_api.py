"""POST /api/search and ZoteroChatbot.search(): the reference desk's no-model search path."""

from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend import clerk_jobs, refer, turn
from backend.interface import ZoteroChatbot
from backend.refer import by_year


# --- endpoint -------------------------------------------------------------------

SETTINGS = {"deskReadQuery": True, "deskReadTimeout": 5, "deskAlsoTry": False, "deskThemes": False}


@pytest.fixture
def client(monkeypatch):
    bot = Mock()
    bot.search.return_value = {"query": "q", "items": [], "known_items": [], "scope": {}, "see_also_count": 0}
    monkeypatch.setattr(main, "chatbot", bot)
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: dict(SETTINGS))
    return TestClient(main.app), bot


def test_empty_query_is_400(client):
    c, bot = client
    r = c.post("/api/search", json={"query": "   "})
    assert r.status_code == 400 and "looking for" in r.json()["detail"]
    bot.search.assert_not_called()


def test_filters_are_cleaned_before_reaching_the_search(client):
    c, bot = client
    r = c.post("/api/search", json={
        "query": "riders",
        "manual_filters": {"year_min": "2015", "year_max": "", "tags": ["Labour", " "], "collections": "PhD",
                           "author": "  ", "unknown": 1},
        "use_metadata_filters": False,
        "item_ids": "1, 2",
    })
    assert r.status_code == 200
    kwargs = bot.search.call_args.kwargs
    assert kwargs["manual_filters"] == {"year_min": 2015, "tags": ["Labour"], "collections": ["PhD"]}
    assert kwargs["use_metadata_filters"] is False
    assert kwargs["filter_item_ids"] == ["1", "2"]
    assert kwargs["read_with_model"] is True and kwargs["read_timeout"] == 5.0


def test_exclusions_and_excluded_items_reach_the_search(client):
    c, bot = client
    c.post("/api/search", json={"query": "q", "manual_filters": {"exclude": ["gig economy"]}, "exclude_item_ids": ["7", "8"]})
    kwargs = bot.search.call_args.kwargs
    assert kwargs["manual_filters"] == {"exclude": ["gig economy"]} and kwargs["exclude_item_ids"] == ["7", "8"]


def test_annotate_streams_events_as_json_lines(client):
    c, bot = client
    bot.annotate.return_value = (e for e in [{"type": "also_try", "suggestions": [], "source": "model"},
                                             {"type": "done", "counts": {}}])
    r = c.post("/api/annotate", json={"query": "q", "items": [
        {"item_id": "1", "title": "T", "passages": [{"page": 3, "text": "x"}, {"page": "bad", "text": "y"}]}]})
    import json
    events = [json.loads(line) for line in r.text.splitlines()]
    assert [e["type"] for e in events] == ["also_try", "done"]
    args, kwargs = bot.annotate.call_args
    assert args[1][0]["passages"][1]["page"] is None  # a non-integer page from the client is dropped
    assert (kwargs["also_try"], kwargs["themes"]) == (False, False)


def test_annotate_needs_a_query(client):
    c, _ = client
    assert c.post("/api/annotate", json={"items": []}).status_code == 400


def test_desk_model_reports_availability_and_measurements(client):
    c, bot = client
    from types import SimpleNamespace
    bot.clerk.model.return_value = "lmstudio/never-measured-model"
    bot.clerk.available.return_value = True
    bot.provider_manager.get_active_provider.return_value = SimpleNamespace(requires_api_key=False)
    body = c.get("/api/desk/model").json()
    assert body == {"available": True, "model": "lmstudio/never-measured-model", "measured": None,
                    "cloud": False, "cloud_allowed": False,
                    "jobs": {"read_query": True, "also_try": False, "themes": False}}


def test_annotate_refuses_a_body_not_sent_as_json(client):
    c, bot = client
    import json
    r = c.post("/api/annotate", content=json.dumps({"query": "q", "items": []}), headers={"Content-Type": "text/plain"})
    assert r.status_code == 422
    bot.annotate.assert_not_called()


def test_annotate_survives_odd_item_shapes_and_uses_one_worker_for_a_local_model(client):
    from types import SimpleNamespace
    c, bot = client
    bot.provider_manager.get_active_provider.return_value = SimpleNamespace(requires_api_key=False)
    bot.annotate.return_value = (e for e in [{"type": "done", "counts": {}}])
    r = c.post("/api/annotate", json={"query": "q", "items": [
        {"item_id": "1", "passages": "not a list", "tags": "x"}, {"item_id": "2", "passages": ["text", {"text": "ok"}]}]})
    assert r.status_code == 200
    args, kwargs = bot.annotate.call_args
    assert args[1][0]["passages"] == [] and args[1][1]["passages"] == [{"page": None, "text": "ok"}]
    assert kwargs["workers"] == 1


def test_the_clerk_may_use_a_cloud_model_only_when_the_desk_allows_it(client, monkeypatch):
    c, bot = client
    c.post("/api/search", json={"query": "q"})
    assert bot.clerk.allow_cloud is False
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {**SETTINGS, "deskClerkCloud": True})
    c.post("/api/search", json={"query": "q"})
    assert bot.clerk.allow_cloud is True


def test_bad_year_is_400(client):
    c, _ = client
    r = c.post("/api/search", json={"query": "q", "manual_filters": {"year_min": "last year"}})
    assert r.status_code == 400 and "year_min" in r.json()["detail"]


def test_dimension_mismatch_explains_the_fix(client):
    c, bot = client
    bot.search.side_effect = RuntimeError("Collection expecting embedding with dimension of 768, got 1024")
    r = c.post("/api/search", json={"query": "q"})
    assert r.status_code == 500 and "re-index" in r.json()["detail"]


# --- orchestration -----------------------------------------------------------------

@pytest.fixture
def bot():
    with patch("backend.interface.ZoteroLibrary"), patch("backend.interface.ChromaClient"), patch("backend.interface.GraphStore"), \
            patch("backend.interface.ConversationStore"):
        bot = ZoteroChatbot(db_path="/nowhere/zotero.sqlite", chroma_path="/nowhere")
    bot.zlib.get_bibliographic.side_effect = lambda ids: {
        i: {"item_id": i, "item_key": f"KEY{i}", "title": f"Title {i}"} for i in ids}
    bot.chroma.item_exists.return_value = True
    bot.provider_manager = Mock()  # must never be called on the search path
    return bot


def hits(*pairs, years=None):
    docs = [f"passage about riders in item {item}" for item, _ in pairs]
    metas = [{"item_id": item, "title": f"Title {item}", "year": (years or {}).get(item, 2020), "page": 1} for item, _ in pairs]
    return {"documents": [docs], "metadatas": [metas]}


def rerank_in_order(scores):
    return lambda query, docs, top_k=None: list(enumerate(scores))[:top_k]


def test_filters_off_still_keeps_scope_phrases_out_of_the_search_text(bot):
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))
    with patch("backend.interface.rerank_passages", rerank_in_order([3.0])):
        out = bot.search("riders since 2015", use_metadata_filters=False)
    assert out["scope"]["topic"] == "riders" and out["scope"]["extracted"] == {} and out["scope"]["read_by"] is None
    assert bot.chroma.query_hybrid_rrf.call_args.kwargs["query"] == "riders"


def test_search_returns_a_ranked_bibliography_with_citations(bot):
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0), ("2", 0), ("1", 0))
    with patch("backend.interface.rerank_passages", rerank_in_order([2.0, 6.0, -6.0])):
        out = bot.search("riders")
    assert [it["item_id"] for it in out["items"]] == ["2", "1"]
    assert out["items"][0]["citation"]["item_key"] == "KEY2"
    assert out["items"][1]["band"] == "good"
    assert out["see_also_count"] == 0
    assert out["scope"] == {"manual": {}, "extracted": {}, "extracted_ignored": False,
                            "topic": "riders", "read_by": "library", "read_reason": ""}
    assert bot.chroma.query_hybrid_rrf.call_args.kwargs["k"] == ZoteroChatbot.DESK_RETRIEVAL_K
    bot.provider_manager.chat.assert_not_called()


def test_scope_read_from_the_query_is_reported_and_applied(bot):
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))
    with patch("backend.interface.rerank_passages", rerank_in_order([2.0])):
        out = bot.search("riders since 2015")
    assert out["scope"]["extracted"] == {"year_min": 2015}
    assert out["scope"]["extracted_ignored"] is False
    where = bot.chroma.query_hybrid_rrf.call_args.kwargs["where"]
    assert "2015" in str(where)
    assert bot.chroma.query_hybrid_rrf.call_args.kwargs["query"] == "riders"  # scope words are not topic
    bot.provider_manager.chat.assert_not_called()


def test_extracted_scope_that_matches_nothing_is_dropped_and_said_so(bot):
    bot.chroma.query_hybrid_rrf.side_effect = [hits(), hits(("1", 0))]
    with patch("backend.interface.rerank_passages", rerank_in_order([2.0])):
        out = bot.search("riders since 2015", manual_filters={"tags": ["Labour"]})
    assert out["scope"]["extracted_ignored"] is True
    retry_where = str(bot.chroma.query_hybrid_rrf.call_args_list[1].kwargs["where"])
    assert "Labour" in retry_where and "2015" not in retry_where  # manual scope survives the retry
    assert [it["item_id"] for it in out["items"]] == ["1"]


def test_nothing_found_is_an_empty_list_not_an_error(bot):
    bot.chroma.query_hybrid_rrf.return_value = hits()
    out = bot.search("zebras")
    assert out["items"] == [] and out["known_items"] == []


def test_a_broken_zotero_database_does_not_break_search(bot):
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))
    bot.zlib.get_bibliographic.side_effect = RuntimeError("database is locked")
    bot.zlib.find_items_by_creator_year.side_effect = RuntimeError("database is locked")
    with patch("backend.interface.rerank_passages", rerank_in_order([2.0])):
        out = bot.search("Woodcock 2020")
    assert out["items"][0]["citation"] is None and out["known_items"] == []


def test_chat_fallback_keeps_an_explicit_item_scope(bot):
    """Regression: the auto-filter fallback used to drop the item-id scope as well."""
    bot.chroma.query_hybrid_rrf.side_effect = [hits(), hits()]
    bot.get_retrieval_limits = Mock(return_value={
        "retrieval_k": 15, "rerank_top_k": 10, "max_snippets_per_paper": 3, "max_total_snippets": 6})
    bot.provider_manager.chat.return_value = Mock(content="answer")
    bot.chat("riders since 2015", filter_item_ids=["7"], use_metadata_filters=True)
    retry_where = bot.chroma.query_hybrid_rrf.call_args_list[1].kwargs["where"]
    assert retry_where == {"item_id": {"$in": ["7"]}}

CHAT_LIMITS = {"retrieval_k": 15, "rerank_top_k": 10, "max_snippets_per_paper": 3, "max_total_snippets": 6}


def chat_citations(bot, groups=None):
    metas = [
        {"item_id": "1", "item_key": "AAAA1111", "title": "One", "year": 2020, "page": 1},
        {"item_id": "2", "title": "Two", "year": 2021, "page": 4},  # indexed before chunks carried the key
        {"item_id": "3", "item_key": "CCCC3333", "title": "Three", "year": 2022, "page": 2},
    ]
    for m in metas:
        if m["item_id"] in (groups or {}):
            m["group_id"] = groups[m["item_id"]]
    bot.chroma.query_hybrid_rrf.return_value = {"documents": [["first", "second", "third"]], "metadatas": [metas]}
    bot.get_retrieval_limits = Mock(return_value=CHAT_LIMITS)
    bot.provider_manager.chat.return_value = Mock(content="One says so [1].")
    with patch("backend.interface.rerank_passages", rerank_in_order([3.0, 2.0, 1.0])):
        return {c["item_id"]: (c["id"], c["item_key"], c["group_id"]) for c in bot.chat("riders")["citations"]}


def test_chat_citations_carry_the_zotero_key_and_group(bot):
    bot.zlib.get_bibliographic.side_effect = lambda ids: {
        "1": {"item_key": "AAAA1111", "group_id": None}, "2": {"item_key": "BBBB2222", "group_id": 555}}
    assert chat_citations(bot, groups={"3": 0}) == {
        "1": (1, "AAAA1111", None), "2": (2, "BBBB2222", 555), "3": (3, "CCCC3333", None)}
    bot.zlib.get_bibliographic.assert_called_once()
    assert sorted(bot.zlib.get_bibliographic.call_args.args[0]) == ["1", "2", "3"]


def test_a_locked_zotero_database_does_not_break_a_chat_answer(bot):
    import sqlite3
    bot.zlib.get_bibliographic.side_effect = sqlite3.OperationalError("database is locked")
    # The index's group answers for Zotero: 0 is My Library, 555 a group. A chunk from before the
    # index kept the group has none, so its group is unknown and its name must not be a link.
    out = chat_citations(bot, groups={"1": 0, "3": 555})
    assert out == {"1": (1, "AAAA1111", None), "2": (2, "", None), "3": (3, "CCCC3333", 555)}


def test_zotero_wins_over_the_index_when_it_can_be_read(bot):
    bot.zlib.get_bibliographic.side_effect = lambda ids: {"1": {"item_key": "AAAA1111", "group_id": 777}}
    out = chat_citations(bot, groups={"1": 0, "2": 0, "3": 0})
    assert out["1"] == (1, "AAAA1111", 777)
    assert out["2"] == (2, "", None) and out["3"] == (3, "CCCC3333", None)  # not in Zotero: the index answers


def test_the_model_reading_sets_topic_and_scope(bot):
    from backend.clerk import Result
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))
    reading = {"topic": "riders", "year_min": 2015, "year_max": None, "author": None, "tags": [],
               "collections": [], "item_types": [], "exclude": []}
    bot.clerk = Mock()
    bot.clerk.run.return_value = Result(reading, "model")
    with patch("backend.interface.rerank_passages", rerank_in_order([2.0])):
        out = bot.search("riders who struck since 2015", read_with_model=True, read_timeout=3)
    assert bot.clerk.run.call_args.kwargs["timeout"] == 3
    assert out["scope"]["read_by"] == "model" and out["scope"]["extracted"] == {"year_min": 2015}
    assert bot.chroma.query_hybrid_rrf.call_args.kwargs["query"] == "riders"


def test_a_failed_model_reading_falls_back_to_the_library_and_says_why(bot):
    from backend.clerk import Result
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))
    bot.clerk = Mock()
    bot.clerk.run.side_effect = lambda job, data, timeout=None: Result(data["library_reading"], "fallback", "timeout")
    with patch("backend.interface.rerank_passages", rerank_in_order([2.0])):
        out = bot.search("riders since 2015", read_with_model=True)
    assert out["scope"]["read_by"] == "library" and out["scope"]["read_reason"] == "timeout"
    assert out["scope"]["extracted"] == {"year_min": 2015}


def test_excluded_terms_drop_matching_passages(bot):
    bot.chroma.query_hybrid_rrf.return_value = {
        "documents": [["riders and medical imaging", "riders on strike"]],
        "metadatas": [[{"item_id": "1", "title": "A", "page": 1}, {"item_id": "2", "title": "B", "page": 1}]]}
    with patch("backend.interface.rerank_passages", rerank_in_order([3.0, 2.0])):
        out = bot.search("riders, not medical imaging")
    assert [it["item_id"] for it in out["items"]] == ["2"]
    assert out["scope"]["extracted"] == {"exclude": ["medical imaging"]}


def test_excluded_items_are_filtered_out_in_the_search(bot):
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))
    with patch("backend.interface.rerank_passages", rerank_in_order([2.0])):
        bot.search("riders", exclude_item_ids=["9"])
    assert bot.chroma.query_hybrid_rrf.call_args.kwargs["where"] == {"item_id": {"$nin": ["9"]}}


def test_annotate_runs_next_searches_and_writes_no_notes():
    from types import SimpleNamespace
    from backend.clerk import Result
    from backend.interface import ZoteroChatbot

    order = []

    class FakeClerk:
        def available(self):
            return True

        def model(self):
            return "fake/model"

        def run(self, job, data):
            order.append(job.name)
            return Result([{"term": "Labour", "relation": "related"}], "model")

    items = [{"item_id": str(i), "title": f"T{i}", "tags": ["Labour"], "band": "good",
              "passages": [{"page": 1, "text": "x"}]} for i in range(5)]
    items.append({"item_id": "s", "title": "Ts", "tags": ["Weak only"], "band": "see_also", "passages": [{"page": 1, "text": "x"}]})
    me = SimpleNamespace(clerk=FakeClerk(), embedding_model_id="none", _vocabulary=lambda: {"common_tags": {"Common"}})
    events = list(ZoteroChatbot.annotate(me, "q", items, themes=False, workers=1))

    assert order == ["also_try"]
    assert [e["type"] for e in events] == ["also_try", "done"]
    assert events[-1]["counts"]["model"] == 1
    # Nothing listed (only "see also" rows): no next searches are suggested from their tags.
    order.clear()
    events = list(ZoteroChatbot.annotate(me, "q", items[5:], themes=False, workers=1))
    assert order == [] and [e["type"] for e in events] == ["done"]


def test_one_failed_annotate_job_does_not_end_the_stream():
    from types import SimpleNamespace
    from backend.clerk import Result
    from backend.interface import ZoteroChatbot

    class Clerk:
        def available(self):
            return True

        def model(self):
            return "m"

        def run(self, job, data):
            if job.name == "also_try":
                raise RuntimeError("embedding service down")
            return Result({1: "Labour"}, "model")

    items = [{"item_id": str(i), "title": f"T{i} labour", "tags": ["Labour"], "band": "good", "passages": [{"page": 1, "text": "x"}]}
             for i in range(9)]
    me = SimpleNamespace(clerk=Clerk(), embedding_model_id="x", _vocabulary=lambda: {"common_tags": set()})
    with patch("backend.clerk_jobs.cluster_items", return_value=[{"id": 1, "item_ids": ["0"], "titles": ["T0"], "tags": [[]]}]):
        events = list(ZoteroChatbot.annotate(me, "q", items, workers=1))
    assert [e["type"] for e in events] == ["themes", "done"] and events[-1]["counts"]["reasons"] == {"error": 1}


def test_an_item_set_aside_is_not_pinned_back_as_the_known_item(bot):
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))
    bot.zlib.find_items_by_creator_year.return_value = ["9"]
    with patch("backend.interface.rerank_passages", rerank_in_order([2.0])):
        assert [k["item_id"] for k in bot.search("Woodcock 2020")["known_items"]] == ["9"]
        assert bot.search("Woodcock 2020", exclude_item_ids=["9"])["known_items"] == []


def test_search_annotate_and_chat_hold_the_model_gate_while_they_run(client, monkeypatch):
    from backend import clerk
    gate = clerk.ModelGate(quiet=0.0)
    monkeypatch.setattr(clerk, "FOREGROUND", gate)
    c, bot = client
    seen = []
    bot.search.side_effect = lambda *a, **k: seen.append(("search", gate.busy())) or {
        "query": "q", "items": [], "known_items": [], "scope": {}, "see_also_count": 0}

    def events():
        seen.append(("annotate", gate.busy()))
        yield {"type": "done", "counts": {}}

    bot.annotate.return_value = events()
    bot.chat.side_effect = lambda *a, **k: seen.append(("chat", gate.busy())) or {"answer": "", "citations": []}
    c.post("/api/search", json={"query": "q"})
    c.post("/api/annotate", json={"query": "q", "items": []})
    c.post("/api/chat", json={"query": "q"})
    assert seen == [("search", True), ("annotate", True), ("chat", True)]
    assert not gate.busy()


def test_annotate_leaves_the_gate_even_when_closing_the_work_fails(client, monkeypatch):
    from backend import clerk
    gate = clerk.ModelGate(quiet=0.0)
    monkeypatch.setattr(clerk, "FOREGROUND", gate)
    c, bot = client

    class Events:
        def __next__(self):
            raise StopIteration

        def close(self):
            raise RuntimeError("generator broke")
    bot.annotate.return_value = Events()
    with pytest.raises(RuntimeError):
        c.post("/api/annotate", json={"query": "q", "items": []})
    assert not gate.busy()


# --- a conversation: the 2026-12-10 session, turn by turn ---------------------------

TOPIC = "What are the central themes in the current LLM de-anonymisation research"


def rerank_all(query, docs, top_k=None):
    return [(i, 5.0 - i) for i in range(len(docs))][:top_k]


@pytest.fixture
def talk(bot):
    from backend.conversation_store import ConversationStore
    bot.conversation_store = ConversationStore()
    bot.provider_manager.active_provider_id = "test"
    bot.provider_manager.chat.return_value = Mock(content="Answer [1].")
    bot._get_context_char_budget = lambda: 24_000
    from backend.clerk import Clerk
    bot.chat_clerk = Clerk(None)  # no model: the rules read every turn
    bot.graph = Mock()
    bot.graph.linked.return_value = {}
    bot.graph.citing_passages.return_value = []
    bot.zlib.get_bibliographic.side_effect = lambda ids: {i: {"item_key": f"KEY{i}", "group_id": None} for i in ids}

    def say(message, found, rerank=rerank_all, years=None, **kwargs):
        bot.chroma.query_hybrid_rrf.reset_mock()
        bot.chroma.query_hybrid_rrf.side_effect = None
        bot.chroma.query_hybrid_rrf.return_value = hits(*[(i, 0) for i in found], years=years)
        bot.provider_manager.chat.reset_mock()
        with patch("backend.interface.rerank_passages", rerank):
            out = bot.chat(message, session_id="s", **kwargs)
        asked = bot.provider_manager.chat.call_args_list  # the answer first; a first turn then asks for a title
        return out, bot.chroma.query_hybrid_rrf.call_args.kwargs, asked[0].kwargs["messages"] if asked else None
    return bot, say


def rerank_low(query, docs, top_k=None):
    return [(i, -6.0) for i in range(len(docs))][:top_k]


def test_a_wider_search_leaves_out_the_papers_already_used(talk):
    bot, say = talk
    out, search, _ = say(TOPIC, ["1", "1", "2", "2"])
    assert out["reading"]["kind"] == "overview" and search["where"] is None and search["per_item"] == 2
    assert [s["citation_id"] for s in out["snippets"]] == [1, 2, 1, 2]  # an overview takes one passage per paper before a second

    out, search, messages = say("Run a wider search of my library on this topic", ["3", "4"])
    assert out["reading"] == {"kind": "wider", "topic": "LLM de-anonymisation", "task": "answer", "lens": ()}  # the overview's topic, without its wording
    # searched with the other spellings of its words (backend/spelling.py)
    assert search["query"] == "LLM de-anonymization de-anonymisation deanonymization deanonymisation" and search["where"] == {"item_id": {"$nin": ["1", "2"]}}
    assert bot.graph.linked.call_args.args[0] == ["3", "4", "1", "2"]  # the papers already used are starting points too
    assert "not used so far" in messages[-1].content and messages[-1].content.splitlines()[-2] == "Say what these sources add to what was said before."
    # earlier turns go without their passages
    assert [m.content for m in messages[1:-1]] == [TOPIC, "Answer [1]."]

    out, search, messages = say("expand the search to include more sources", ["5"])
    assert search["query"] == "LLM de-anonymization de-anonymisation deanonymization deanonymisation" and search["where"] == {"item_id": {"$nin": ["1", "2", "3", "4"]}}
    # only the last exchange is sent again; the question before it is listed, its answer is not
    assert [m.content for m in messages[1:-1]] == ["Run a wider search of my library on this topic", "Answer [1]."]
    assert messages[-1].content.startswith(f"Earlier questions in this conversation, for context only:\n1. {TOPIC}")


def test_a_question_without_its_own_topic_is_searched_with_the_conversations(talk):
    _, say = talk
    say(TOPIC, ["1"])
    out, search, messages = say("What are some current limitations of the research", ["1"])
    assert out["reading"]["kind"] == "question" and "de-anonymisation" in search["query"] and search["where"] is None
    assert "(Searched the library for: " in messages[-1].content


def test_a_follow_up_takes_a_new_paper_only_when_it_is_on_the_conversations_topic(talk):
    _, say = talk
    say(TOPIC, ["1"])

    def rerank(query, docs, top_k=None):  # item 6 has a limitations section, about something else
        topic_alone = query == "LLM de-anonymization"
        return [(i, -5.0 if topic_alone and "item 6" in d else 4.0) for i, d in enumerate(docs)][:top_k]
    out, _, _ = say("What are some current limitations of the research", ["1", "6", "7"], rerank=rerank)
    assert [s["title"] for s in out["snippets"]] == ["Title 1", "Title 7"]
    # a message with a topic of its own is taken at its word
    out, _, _ = say("How do riders in item 6 organise without a union?", ["6"], rerank=rerank)
    assert [s["title"] for s in out["snippets"]] == ["Title 6"]


def test_only_a_question_about_the_sources_is_kept_to_them(talk):
    _, say = talk
    say(TOPIC, ["1", "2"])
    _, search, messages = say("Which of these is the earliest, and what does it argue?", ["1"])
    assert search["where"] == {"item_id": {"$in": ["1", "2"]}}
    assert "the sources discussed so far" in messages[-1].content


def test_a_question_about_the_sources_does_not_become_the_topic(talk):
    _, say = talk
    say(TOPIC, ["1", "2"])
    say("Which of the papers is about tool-integrated agents?", ["1"])
    out, _, _ = say("Run a wider search of my library on this topic", ["3"])
    assert out["reading"] == {"kind": "wider", "topic": "LLM de-anonymisation", "task": "answer", "lens": ()}


def test_newly_attached_papers_each_get_a_passage_and_are_marked(talk):
    _, say = talk
    say(TOPIC, ["1", "2"])
    # the paper already discussed outranks the two new ones, three passages to one each
    out, search, messages = say("I've added two new papers to the context, see if they bring anything new to the table",
                                ["2", "2", "2", "7", "8"], filter_item_ids=["2", "7", "8"])
    assert search["where"] == {"item_id": {"$in": ["2", "7", "8"]}} and "de-anonymisation" in search["query"]
    assert [s["title"] for s in out["snippets"]][:3] == ["Title 7", "Title 8", "Title 2"]
    assert [bool(s.get("new")) for s in out["snippets"]][:3] == [True, True, False]
    assert "Title 7 (new)" in messages[-1].content and "Title 2 (new)" not in messages[-1].content


def test_a_linked_paper_enters_the_answer_when_its_passage_competes(talk):
    bot, say = talk
    bot.graph.linked.return_value = {"9": {"cited_by": 2, "cites": 0, "shared": 0, "of": 2}}
    bot.chroma.query_hybrid_rrf.side_effect = None

    def search(**kwargs):
        return hits(("9", 0)) if kwargs["where"] == {"item_id": {"$in": ["9"]}} else hits(("1", 0), ("2", 0))
    with patch("backend.interface.rerank_passages", rerank_all):
        bot.chroma.query_hybrid_rrf.side_effect = search
        out = bot.chat("How do agents re-identify people from anonymised interview transcripts?")
    assert bot.graph.linked.call_args.args[0] == ["1", "2"]
    # its best passage scores 5.0, level with the search's best
    assert [(s["title"], s.get("via")) for s in out["snippets"]] == [("Title 1", None), ("Title 9", "graph"), ("Title 2", None)]


def test_search_lists_papers_connected_to_the_results(bot):
    bot.graph = Mock()
    bot.graph.linked.return_value = {"9": {"cited_by": 2, "cites": 0, "shared": 0, "of": 2},
                                     "3": {"cited_by": 1, "cites": 0, "shared": 0, "of": 1},
                                     "7": {"cited_by": 0, "cites": 1, "shared": 0, "of": 1},
                                     "8": {"cited_by": 0, "cites": 1, "shared": 0, "of": 1}}

    def search(**kwargs):
        scoped = (kwargs["where"] or {}).get("item_id", {}).get("$in")
        return hits(*[(i, 0) for i in scoped]) if scoped else hits(("1", 0), ("2", 0), ("3", 0))

    def rerank(query, docs, top_k=None):  # items 3 and 7 match weakly, item 8 not at all
        low = {"item 3": 0.0, "item 7": 0.0, "item 8": -3.0}
        return [(i, next((v for k, v in low.items() if k in d), 4.0)) for i, d in enumerate(docs)][:top_k]
    bot.chroma.query_hybrid_rrf.side_effect = search
    with patch("backend.interface.rerank_passages", rerank):
        out = bot.search("riders")
    assert bot.graph.linked.call_args.args[0] == ["1", "2"]  # only the best results are starting points
    # a linked paper already in the list is marked where it stands; the others follow, most-linked first.
    # Linked to one result only, a paper needs a passage that matches at least weakly: 8 has none.
    assert [(it["item_id"], it.get("linked", {}).get("of")) for it in out["items"]] == [("1", None), ("2", None), ("3", 1)]
    assert [(it["item_id"], it["linked"]["of"], it["rank"], it["citation"]["item_key"]) for it in out["connected"]] == [
        ("9", 2, 0, "KEY9"), ("7", 1, 0, "KEY7")]


def test_search_without_a_graph_has_no_connected_papers(bot):
    bot.graph = None
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))
    with patch("backend.interface.rerank_passages", rerank_in_order([3.0])):
        assert bot.search("riders")["connected"] == []


def _rerank_all_well(query, docs, top_k=None):
    return [(i, 4.0) for i in range(len(docs))][:top_k]


def _linked_graph(bot):
    bot.graph = Mock()
    bot.graph.linked.return_value = {"9": {"cited_by": 2, "cites": 0, "shared": 0, "of": 2},
                                     "3": {"cited_by": 1, "cites": 0, "shared": 0, "of": 1}}

    def search(**kwargs):
        scoped = (kwargs["where"] or {}).get("item_id", {}).get("$in")
        return hits(*[(i, 0) for i in scoped]) if scoped else hits(("1", 0), ("2", 0), ("3", 0))
    bot.chroma.query_hybrid_rrf.side_effect = search


def test_connected_can_be_asked_for_after_the_list_and_is_the_same(bot):
    _linked_graph(bot)
    with patch("backend.interface.rerank_passages", _rerank_all_well):
        whole = bot.search("riders")
        bot.graph.linked.reset_mock()
        part = bot.search("riders", with_connected=False)
        assert not bot.graph.linked.called  # the list does not wait for the graph
        late = bot.connected_for(part["items"], part["scope"]["topic"], part["scope"]["manual"], part["scope"]["extracted"])
    assert "connected" not in part and "connected" not in part["timing_ms"]
    for it in part["items"]:  # what the late answer marks is what the whole search marked
        if it["item_id"] in late["linked"]:
            it["linked"] = late["linked"][it["item_id"]]
    assert part["items"] == whole["items"] and part["known_items"] == whole["known_items"]
    assert late["connected"] == whole["connected"] and [it["item_id"] for it in late["connected"]] == ["9"]
    assert late["connected"][0]["citation"]["item_key"] == "KEY9"
    assert late["linked"] == {"3": {"cited_by": 1, "cites": 0, "shared": 0, "of": 1}}


def test_connected_for_keeps_the_exclusions_the_search_read(bot):
    _linked_graph(bot)
    with patch("backend.interface.rerank_passages", _rerank_all_well):
        late = bot.connected_for([{"item_id": "1", "band": "strong"}], "riders", {"exclude": ["item 9"]}, {"exclude": ["item 3"]})
    assert late["connected"] == []  # 9 is excluded by the reader's own phrase, 3 by the one the search read from the request


def test_connected_for_items_that_no_longer_exist_is_harmless(bot):
    bot.graph = Mock()
    bot.graph.linked.return_value = {}
    assert bot.connected_for([{"item_id": "gone", "band": "strong"}], "riders") == {"connected": [], "linked": {}}
    bot.graph = None
    assert bot.connected_for([{"item_id": "1", "band": "strong"}], "riders") == {"connected": [], "linked": {}}


def test_connected_endpoint_passes_what_the_search_returned(client):
    c, bot = client
    bot.connected_for.return_value = {"connected": [], "linked": {}}
    r = c.post("/api/search/connected", json={
        "topic": "riders", "extracted": {"exclude": ["x"]}, "manual_filters": {"year_min": "2015"}, "exclude_item_ids": "4",
        "items": [{"item_id": 1, "band": "strong"}, {"band": "good"}, "junk"]})
    assert r.status_code == 200 and r.json() == {"connected": [], "linked": {}}
    assert bot.connected_for.call_args.args == (
        [{"item_id": "1", "band": "strong"}], "riders", {"year_min": 2015}, {"exclude": ["x"]}, ["4"])


def test_search_endpoint_can_leave_connected_out(client):
    c, bot = client
    c.post("/api/search", json={"query": "q", "connected": False})
    assert bot.search.call_args.kwargs["with_connected"] is False
    c.post("/api/search", json={"query": "q"})
    assert bot.search.call_args.kwargs["with_connected"] is True


@pytest.mark.parametrize("body", [{}, {"topic": "t", "items": []}, {"items": [{"item_id": "1"}]},
                                  {"topic": "t", "items": [{"item_id": "1"}], "extracted": [1]}])
def test_connected_endpoint_wants_a_topic_and_items(client, body):
    c, bot = client
    assert c.post("/api/search/connected", json=body).status_code == 400
    bot.connected_for.assert_not_called()


def test_a_question_nothing_matches_gets_a_fixed_reply_and_no_model_call(talk):
    bot, say = talk
    say(TOPIC, ["1"])
    out, _, asked = say("How do riders organise without a union?", ["3", "4"], rerank=rerank_low)
    assert out["summary"] == ("Nothing in your whole library matched this closely enough to answer from. "
                              "You can search wider, or ask it another way.")
    assert out["snippets"] == [] and out["citations"] == [] and asked is None
    assert out["from_app"] is True  # the window labels it so; a model's answer carries no such key
    assert [s["item_id"] for s in bot.conversation_store.cited_sources("s")] == ["1"]  # 3 and 4 were not used
    # the reply is the last exchange of the next turn, and the topic it could not answer is the conversation's
    out, search, messages = say("Run a wider search of my library on this topic", ["5"])
    assert [m.content for m in messages[1:-1]] == ["How do riders organise without a union?", out_of(bot, "your whole library")]
    assert "riders" in search["query"]


def test_an_overview_whose_topic_words_find_nothing_is_searched_again_as_the_whole_message(talk):
    bot, say = talk
    message = "Give me the big picture on gig riders and unions in my library"
    queries = []

    def rerank(query, docs, top_k=None):  # only the whole message matches
        queries.append(query)
        return [(i, 3.0 if "library" in query else -6.0) for i in range(len(docs))][:top_k]
    out, _, _ = say(message, ["3", "4"], rerank=rerank)
    assert out["reading"]["kind"] == "overview" and [s["citation_id"] for s in out["snippets"]] == [1, 2]
    assert queries[0] == turn.bare(message, 1) != message and queries[-1] == message
    assert bot.conversation_store.topic("s") == turn.bare(message)  # the phrase that found the passages


def test_an_overview_whose_topic_words_match_is_searched_once(talk):
    bot, say = talk
    out, _, _ = say("Give me the big picture on gig riders and unions in my library", ["3"])
    assert out["snippets"] and bot.chroma.query_hybrid_rrf.call_count == 1
    assert bot.conversation_store.topic("s") == "big picture gig riders unions"


def out_of(bot, scope):
    return bot.NOT_COVERED.format(scope=scope)


def test_a_wider_search_that_finds_nothing_says_so_without_the_model(talk):
    bot, say = talk
    say(TOPIC, ["1"])
    out, _, asked = say("Run a wider search of my library on this topic", ["3", "4"], rerank=rerank_low)
    assert out["summary"] == "A wider search found nothing more on this in your library." and asked is None
    assert [s["item_id"] for s in bot.conversation_store.cited_sources("s")] == ["1"]


def test_attached_papers_are_answered_from_however_weakly_they_match(talk):
    _, say = talk
    out, _, asked = say("what do these say about riders?", ["1", "1"], rerank=rerank_low, filter_item_ids=["1"])
    assert len(out["snippets"]) == 2 and "Title 1" in asked[-1].content


def test_attached_papers_are_told_when_no_passage_matched_the_question_closely(talk):
    _, say = talk
    weak = "None of these passages matched the question closely."
    _, _, asked = say("what is the chemistry of sourdough?", ["1", "2"], rerank=rerank_low, filter_item_ids=["1", "2"])
    assert weak in asked[-1].content and "do not answer from general knowledge" in asked[-1].content
    assert asked[-1].content.index(weak) > asked[-1].content.index("The question again:")  # in the closing part, before the form
    assert "Form:" in asked[-1].content.split(weak)[1]
    out, _, asked = say("what do these say about riders?", ["1", "2"], filter_item_ids=["1", "2"])  # a passage matched
    assert "from_app" not in out
    assert weak not in asked[-1].content
    one = lambda query, docs, top_k=None: [(i, 3.0 if i == 0 else -6.0) for i in range(len(docs))][:top_k]
    _, _, asked = say("what do these say about riders?", ["1", "2"], rerank=one, filter_item_ids=["1", "2"])  # one is enough
    assert weak not in asked[-1].content
    _, _, asked = say("what do these say about riders?", ["1", "2"])  # not attached: the floor already refused weak ones
    assert weak not in asked[-1].content


def test_a_first_question_nothing_matches_still_gets_a_title(talk):
    bot, say = talk
    bot.generate_session_title = Mock(return_value="Riders and unions")
    out, _, _ = say("How do riders organise without a union?", ["3"], rerank=rerank_low)
    assert out["summary"] == out_of(bot, "your whole library") and out["generated_title"] == "Riders and unions"
    assert bot.chat("How do riders organise without a union?")["generated_title"] is None  # no session, no title


def test_an_answer_that_cites_by_author_and_year_comes_back_with_its_number(talk):
    bot, say = talk
    bot.zlib.get_bibliographic.side_effect = lambda ids: {
        i: {"item_key": f"KEY{i}", "group_id": None, "creators": [{"last": "Lipton", "role": "author"}]} for i in ids}
    bot.provider_manager.chat.return_value = Mock(content="Lipton (2020) argues it is vague, and so do others [7].")
    out, _, _ = say(TOPIC, ["1"])
    assert out["summary"] == "Lipton (2020) [1] argues it is vague, and so do others."
    assert bot.conversation_store.get_messages("s")[-1].content == out["summary"]  # the repaired text is what is stored


# --- a request for a kind of passage reads each paper's passages of that role --------

LIMITS = {"retrieval_k": 15, "rerank_top_k": 10, "max_snippets_per_paper": 3, "max_total_snippets": 20}


def index_holds(bot, **papers):
    """What the index holds of each paper, {item id: [(text, section), ...]}, as chroma.collection.get and _hydrate give it."""
    def ids(where, include):
        item = where["item_id"]
        return {"ids": [f"{item}:{n}" for n in range(len(papers.get(item, [])))]}

    def hydrate(chunk_ids):
        return {c: (papers[c.split(":")[0]][int(c.split(":")[1])][0],
                    {"item_id": c.split(":")[0], "title": f"Title {c.split(':')[0]}", "year": 2020, "page": 3,
                     "section": papers[c.split(":")[0]][int(c.split(":")[1])][1]}) for c in chunk_ids}
    bot.chroma.collection.get.side_effect = ids
    bot.chroma._hydrate.side_effect = hydrate


def test_a_request_for_limitations_searches_the_topic_and_reads_the_role_passages(talk):
    bot, say = talk
    bot.get_retrieval_limits = lambda **kw: dict(LIMITS)
    index_holds(bot, **{"1": [("Perplexity is computed on held-out posts.", "3 Methods"),
                              ("A limitation of our approach is its reliance on long texts.", "6 Discussion"),
                              ("We did not test other languages.", "Limitations")],
                        "7": [("Plain text about the topic.", "2 Background")]})
    say(TOPIC, ["1", "2"])
    out, search, messages = say("What are some current limitations of the research", ["1", "7"])
    assert out["reading"]["task"] == "gaps" and out["reading"]["lens"] == ("limitation", "open")
    assert search["query"] == "LLM de-anonymization de-anonymisation deanonymization deanonymisation"  # the topic alone, without "limitations"
    text = messages[-1].content
    assert "A limitation of our approach is its reliance on long texts." in text and "We did not test other languages." in text
    assert "passage about riders in item 7" in text  # no limitation passage in item 7: it keeps what the search chose
    assert "Perplexity is computed" not in text
    closing = text.split("\n\n---\n\n")[-1]
    assert closing.startswith("The question again: What are some current limitations of the research")
    assert "only the limitations and open problems the sources state themselves" in closing and text.endswith(closing)


def test_a_role_passage_comes_with_the_papers_best_ordinary_passage(talk):
    bot, say = talk
    index_holds(bot, **{"1": [("We assume a closed set of authors.", "3 Setting")]})
    say(TOPIC, ["1"])
    out, _, _ = say("contrast these two papers in terms of their definitions and assumptions", ["1"])
    assert out["reading"]["lens"] == ("definition", "assumption")
    assert [s["snippet"] for s in out["snippets"]] == ["We assume a closed set of authors.", "passage about riders in item 1"]


def test_a_request_for_a_role_reads_at_most_four_papers(talk):
    bot, say = talk
    bot.get_retrieval_limits = lambda **kw: dict(LIMITS)
    index_holds(bot, **{str(n): [("Further research is needed here.", "7 Conclusion")] for n in range(1, 8)})
    say(TOPIC, ["1"])
    out, _, _ = say("What are some current limitations of the research", [str(n) for n in range(1, 8)])
    assert [s["title"] for s in out["snippets"]][:4] == ["Title 1", "Title 2", "Title 3", "Title 4"]
    assert {s["citation_id"] for s in out["snippets"]} == {1, 2, 3, 4}


def test_a_plain_question_is_answered_from_the_ordinary_search(talk):
    bot, say = talk
    index_holds(bot, **{"1": [("A limitation of our approach is its reliance on long texts.", "Limitations")]})
    say(TOPIC, ["1"])
    bot.chroma.collection.get.reset_mock()
    out, search, messages = say("How do riders in item 1 organise without a union?", ["1"])
    assert out["reading"]["task"] == "answer" and out["reading"]["lens"] == ()
    bot.chroma.collection.get.assert_not_called()
    assert search["query"].startswith("How do riders in item 1 organi")  # the message as it stands, with its spellings
    assert messages[-1].content.split("\n\n---\n\n")[-1].splitlines()[1].startswith("Answer from these passages")


def test_a_question_about_one_source_is_searched_for_that_source_only(talk):
    _, say = talk
    say(TOPIC, ["1", "2", "3"])
    out, search, messages = say("is the second one about bars or events?", ["2"])
    assert search["where"] == {"item_id": {"$in": ["2"]}}
    assert messages[-1].content.split("\n\n---\n\n")[-1].splitlines()[1] == "This question is about [2]."
    assert out["reading"]["about"] == [2]


def test_a_date_order_question_about_the_sources_is_answered_by_the_app(talk):
    bot, say = talk
    say(TOPIC, ["1", "2", "3"], years={"1": 2019, "2": 2016, "3": 2017})
    query = "which of them was published first"
    bot.provider_manager.chat.reset_mock()
    bot.chroma.query_hybrid_rrf.reset_mock()
    out = bot.chat(query, session_id="s")  # no search runs, so the say helper, which reads one, is not used
    sources = bot.conversation_store.cited_sources("s")
    assert out["summary"] == by_year(sources, "oldest") and out["summary"].startswith("By year, the oldest is [2]")
    assert out["from_app"] is True
    assert [c["id"] for c in out["citations"]] == [1, 2, 3]
    bot.provider_manager.chat.assert_not_called()  # the model was not asked for this turn
    bot.chroma.query_hybrid_rrf.assert_not_called()
    stored = bot.conversation_store.get_messages("s")
    assert stored[-1].role == "assistant" and stored[-1].content == out["summary"]
    assert [m.content for m in stored if m.role == "user"].count(query) == 1


def test_a_sources_question_that_names_none_searches_every_earlier_source(talk):
    bot, say = talk
    say(TOPIC, ["1", "2"])
    message = "Which paper is about tool-integrated agents?"
    store = bot.conversation_store
    assert refer.resolve(message, store.last_sources("s"), store.cited_sources("s")) is None
    out, search, messages = say(message, ["1"])
    assert search["where"] == {"item_id": {"$in": ["1", "2"]}}
    assert "This question is about" not in messages[-1].content
    assert "about" not in out["reading"]


def test_the_ordinal_counts_over_the_last_answers_sources(talk):
    bot, say = talk
    say(TOPIC, ["1", "2"])
    say("How do riders in item 3 organise without a union?", ["3", "4"])
    assert [s["id"] for s in bot.conversation_store.last_sources("s")] == [3, 4]
    _, search, _ = say("what is the first one about?", ["3"])
    assert search["where"] == {"item_id": {"$in": ["3"]}}


# --- KEEP_SOURCE: a small model may remove a paper that only shares a word with the question -------

class _Keeper:
    """Stands in for the chat's clerk for KEEP_SOURCE: `verdicts` maps a title to keep (True, the default) or remove.
    Every other job runs for real."""

    def __init__(self, real, verdicts=None):
        self.real, self.verdicts, self.asked = real, verdicts or {}, []

    def run(self, job, data, timeout=None):
        if job is not clerk_jobs.KEEP_SOURCE:
            return self.real.run(job, data, timeout=timeout)
        self.asked.append(data)
        return type("R", (), {"value": self.verdicts.get(data["title"], True)})()


def _keeper(bot, monkeypatch, verdicts=None):
    keeper = _Keeper(bot.chat_clerk, verdicts)
    monkeypatch.setattr(bot, "chat_clerk", keeper)
    return keeper


def test_a_paper_under_the_cut_that_the_model_removes_takes_all_its_passages_out(talk, monkeypatch):
    bot, say = talk
    keeper = _keeper(bot, monkeypatch, {"Title 2": False})
    _, _, asked = say("How do riders organise without a union?", ["1", "2", "3"])
    assert [d["title"] for d in keeper.asked] == ["Title 1", "Title 2", "Title 3"]
    assert {d["question"] for d in keeper.asked} == {"How do riders organise without a union?"}
    text = asked[-1].content
    assert "passage about riders in item 1" in text and "passage about riders in item 3" in text
    assert "passage about riders in item 2" not in text


def test_a_paper_scoring_the_cut_or_more_is_never_asked(talk, monkeypatch):
    bot, say = talk
    keeper = _keeper(bot, monkeypatch, {"Title 1": False, "Title 2": False})

    def rerank(query, docs, top_k=None):
        return [(i, 6.0 if "item 1" in d else 3.0) for i, d in enumerate(docs)][:top_k]
    out, _, asked = say("How do riders organise without a union?", ["1", "2"], rerank=rerank)
    assert [d["title"] for d in keeper.asked] == ["Title 2"]
    assert "passage about riders in item 1" in asked[-1].content


def test_when_the_model_removes_every_paper_the_reply_is_the_fixed_one_and_the_answer_is_not_asked(talk, monkeypatch):
    bot, say = talk
    say(TOPIC, ["1"])
    _keeper(bot, monkeypatch, {"Title 3": False, "Title 4": False})
    out, _, asked = say("How do riders organise without a union?", ["3", "4"])
    assert out["summary"] == out_of(bot, "your whole library") and out["from_app"] is True
    assert asked is None


def test_only_the_first_eight_papers_under_the_cut_are_asked(talk, monkeypatch):
    bot, say = talk
    bot.get_retrieval_limits = lambda **kw: dict(LIMITS)
    keeper = _keeper(bot, monkeypatch, {f"Title {n}": False for n in range(1, 11)})

    def rerank(query, docs, top_k=None):  # all ten stay above the chat floor (-1.9) and under the cut (5.4)
        return [(i, 4.0 - 0.1 * i) for i in range(len(docs))][:top_k]
    out, _, _ = say("How do riders organise without a union?", [str(n) for n in range(1, 11)], rerank=rerank)
    assert [d["title"] for d in keeper.asked] == [f"Title {n}" for n in range(1, 9)]
    assert [s["title"] for s in out["snippets"]] == ["Title 9", "Title 10"]


def test_attached_papers_and_a_turn_kept_to_earlier_sources_are_not_asked(talk, monkeypatch):
    bot, say = talk
    keeper = _keeper(bot, monkeypatch, {"Title 1": False, "Title 2": False})
    out, _, _ = say("what do these say about riders?", ["1", "2"], rerank=rerank_low, filter_item_ids=["1", "2"])
    assert len(out["snippets"]) == 2 and keeper.asked == []
    say(TOPIC, ["1", "2"])
    keeper.asked.clear()
    say("Which of these is the earliest, and what does it argue?", ["1"])
    assert keeper.asked == []


def test_keep_sources_takes_out_every_passage_of_a_vetoed_paper_and_asks_about_its_best(bot, monkeypatch):
    keeper = _keeper(bot, monkeypatch, {"Title A": False})
    docs = ["a1", "b1", "a2"]
    metas = [{"item_id": "A", "title": "Title A"}, {"item_id": "B", "title": "Title B"}, {"item_id": "A", "title": "Title A"}]
    out_docs, out_metas, out_scores = bot._keep_sources("q", docs, metas, [3.0, 2.0, 4.0])
    assert out_docs == ["b1"] and out_metas == [metas[1]] and out_scores == [2.0]
    assert [d["passage"] for d in keeper.asked] == ["a2", "b1"]


# --- each passage is read with the text around it (_widen) -----------------------

def chunked_hits(*rows):
    """rows: (item, chunk_idx, text, section), as the index returns the passages a search found."""
    return {"documents": [[r[2] for r in rows]],
            "metadatas": [[{"item_id": r[0], "chunk_idx": r[1], "section": r[3], "title": f"Title {r[0]}", "year": 2020, "page": 1}
                           for r in rows]]}


def index_chunks(bot, *rows):
    """The index's chunks as _hydrate gives them: {chunk id: (text, metadata)} for the ids it knows."""
    held = {f"{item}:{idx}": (text, {"item_id": item, "chunk_idx": idx, "section": section, "title": f"Title {item}", "year": 2020, "page": 1})
            for item, idx, text, section in rows}
    bot.chroma._hydrate.side_effect = lambda ids: {i: held[i] for i in ids if i in held}


def ask_chunks(bot, rows, message="Does the method use held-out posts?"):
    bot.chroma.query_hybrid_rrf.side_effect = None
    bot.chroma.query_hybrid_rrf.return_value = chunked_hits(*rows)
    bot.provider_manager.chat.reset_mock()
    with patch("backend.interface.rerank_passages", rerank_all):
        out = bot.chat(message, session_id="s")
    return out, bot.provider_manager.chat.call_args_list[0].kwargs["messages"][-1].content


def test_a_passage_is_read_with_the_passages_before_and_after_it_in_its_section(talk):
    bot, _ = talk
    index_chunks(bot, ("1", 0, "Alpha text.", "3 Methods"), ("1", 1, "Beta text.", "3 Methods"), ("1", 2, "Gamma text.", "3 Methods"))
    out, text = ask_chunks(bot, [("1", 1, "Beta text.", "3 Methods")])
    assert "Alpha text. Beta text. Gamma text." in text
    snippet = out["snippets"][0]
    assert snippet["snippet"] == "Beta text." and snippet["context"] == "Alpha text. Beta text. Gamma text."


def test_a_passage_is_not_joined_to_a_neighbour_in_another_section(talk):
    bot, _ = talk
    index_chunks(bot, ("1", 0, "Alpha text.", "1 Intro"), ("1", 1, "Beta text.", "3 Methods"), ("1", 2, "Gamma text.", "3 Methods"))
    out, text = ask_chunks(bot, [("1", 1, "Beta text.", "3 Methods")])
    assert out["snippets"][0]["context"] == "Beta text. Gamma text."
    assert "Alpha" not in text


def test_adjacent_passages_of_one_paper_do_not_repeat_each_other(talk):
    bot, _ = talk
    index_chunks(bot, ("1", 0, "A text.", "3 Methods"), ("1", 1, "B text.", "3 Methods"), ("1", 2, "C text.", "3 Methods"))
    out, text = ask_chunks(bot, [("1", 0, "A text.", "3 Methods"), ("1", 1, "B text.", "3 Methods")])
    assert text.count("A text.") == 1 and text.count("B text.") == 1
    by_text = {s["snippet"]: s for s in out["snippets"]}
    assert "context" not in by_text["A text."] and by_text["B text."]["context"] == "B text. C text."


def test_passages_past_the_context_share_are_not_widened(talk):
    bot, _ = talk
    bot.WIDEN_SHARE = 50 / bot._get_context_char_budget()  # the widened text may take 50 characters
    index_chunks(bot, ("1", 0, "Alpha passage text one.", "3 Methods"), ("1", 1, "Beta passage text two.", "3 Methods"),
                 ("2", 0, "One passage text here.", "3 Methods"), ("2", 1, "Two passage text.", "3 Methods"))
    out, text = ask_chunks(bot, [("1", 1, "Beta passage text two.", "3 Methods"), ("2", 1, "Two passage text.", "3 Methods")])
    first, second = out["snippets"]
    assert first["context"] == "Alpha passage text one. Beta passage text two."
    assert "context" not in second
    assert "Alpha passage text one. Beta passage text two." in text and "One passage text here." not in text


def test_an_index_that_cannot_be_read_leaves_the_answer_as_it_is(talk):
    bot, _ = talk
    bot.chroma._hydrate.side_effect = RuntimeError("index unreadable")
    out, text = ask_chunks(bot, [("1", 1, "Beta text.", "3 Methods")])
    assert out["summary"] == "Answer [1]." and all("context" not in s for s in out["snippets"])
    assert "Beta text." in text


def test_a_passage_without_a_chunk_number_is_left_alone(talk):
    bot, _ = talk
    bot.chroma.query_hybrid_rrf.side_effect = None
    bot.chroma.query_hybrid_rrf.return_value = hits(("1", 0))  # no chunk_idx in the metadata
    with patch("backend.interface.rerank_passages", rerank_all):
        out = bot.chat("Does the method use held-out posts?", session_id="s")
    assert "context" not in out["snippets"][0] and out["snippets"][0]["snippet"] == "passage about riders in item 1"
    bot.chroma._hydrate.assert_not_called()


# --- passages in which other papers cite the top papers ----------------------------

CITING = "A later paper re-identifies the interviewees from their transcripts."


def _citing_hit(bot, passage=CITING, item="9", chunk=0):
    bot.graph.citing_passages.return_value = [f"{item}:{chunk}"]
    bot.chroma._hydrate.return_value = {f"{item}:{chunk}": (passage, {"item_id": item, "chunk_idx": chunk, "title": f"Title {item}", "year": 2021, "page": 3})}


def test_a_passage_citing_a_top_paper_is_added_and_marked_though_the_search_missed_it(talk):
    bot, say = talk
    _citing_hit(bot)
    out, _, messages = say("How do agents re-identify people from anonymised interview transcripts?", ["1", "2"])
    assert ("Title 9", "graph") in [(s["title"], s.get("via")) for s in out["snippets"]]
    assert bot.graph.citing_passages.call_args.args[0] == ["1", "2"]
    assert CITING in messages[-1].content


def test_a_citing_passage_the_turn_already_holds_is_not_added_twice(talk):
    bot, say = talk
    _citing_hit(bot, passage="passage about riders in item 1", item="1", chunk=0)
    bot.chroma._hydrate.return_value = {"1:0": ("passage about riders in item 1", {"item_id": "1", "title": "Title 1", "year": 2020, "page": 1})}
    out, _, messages = say("How do agents re-identify people from anonymised interview transcripts?", ["1", "2"])
    assert [s["title"] for s in out["snippets"]] == ["Title 1", "Title 2"]
