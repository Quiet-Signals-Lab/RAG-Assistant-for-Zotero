from unittest.mock import Mock

import pytest

from backend.clerk import Result
from backend.graph import aspects
from backend.graph.service import GraphService
from backend.graph.store import GraphStore, ItemFacts, Link
from backend.vector_db import ChromaClient

TEXTS = {"We fine-tune BERT.": "method", "A RoBERTa model, fine-tuned.": "method",
         "Accuracy rose.": "finding", "Scores improved.": "data"}


@pytest.fixture
def world(tmp_path):
    chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model")
    return chroma, GraphStore(chroma.fts_path)


def paper(chroma, store, item_id, passages):
    chroma.add_chunks(
        ids=[f"{item_id}:{i}" for i in range(len(passages))], documents=[t for t, _ in passages],
        metadatas=[{"item_id": item_id, "chunk_idx": i, "page": i + 1, "section": s} for i, (_, s) in enumerate(passages)],
        embeddings=[[1.0, 0.0, 0.0, 0.0]] * len(passages))
    store.set_facts(ItemFacts(item_id, item_key=f"KEY{item_id}", title=f"Paper {item_id}", year=2020))


def seed(chroma, store):
    paper(chroma, store, "1", [("We fine-tune BERT.", "Method"), ("Accuracy rose.", "Results")])
    paper(chroma, store, "2", [("A RoBERTa model, fine-tuned.", "Introduction"), ("Scores improved.", "Results")])
    store.replace_links("1", "similar", [Link("1", "2", "similar", "1:0", "2:0", 0.9), Link("1", "2", "similar", "1:1", "2:1", 0.8)])
    store.replace_links("2", "similar", [Link("2", "1", "similar", "2:0", "1:0", 0.9)])


def recorder(answers=None):
    asked = []

    def ask(job, data):
        asked.append(data["text"])
        return (answers or {}).get(data["text"]) or Result(TEXTS[data["text"]], "model")
    return asked, ask


def test_label_item_labels_both_ends_of_its_similar_links_once(world):
    chroma, store = world
    seed(chroma, store)
    asked, ask = recorder()
    assert aspects.count_unlabelled(store, ["1", "2"]) == 4
    aspects.label_item("1", store=store, chroma=chroma, ask=ask)
    assert asked == ["We fine-tune BERT.", "A RoBERTa model, fine-tuned.", "Accuracy rose.", "Scores improved."]
    assert store.aspects(["1:0", "2:0", "1:1", "2:1", "9:9"]) == {"1:0": "method", "2:0": "method", "1:1": "finding", "2:1": "data"}
    aspects.label_item("2", store=store, chroma=chroma, ask=ask)
    assert len(asked) == 4 and aspects.count_unlabelled(store, ["1", "2"]) == 0


def test_label_item_examines_only_its_best_links(world, monkeypatch):
    chroma, store = world
    seed(chroma, store)
    monkeypatch.setattr(aspects, "ASPECT_LINKS_PER_ITEM", 1)
    asked, ask = recorder()
    aspects.label_item("1", store=store, chroma=chroma, ask=ask)
    assert asked == ["We fine-tune BERT.", "A RoBERTa model, fine-tuned."]


def test_a_model_that_stops_answering_stops_the_paper_and_keeps_what_was_done(world):
    chroma, store = world
    seed(chroma, store)
    down = Result("problem", "fallback", "provider_error: ConnectionError: refused")
    _, ask = recorder({"A RoBERTa model, fine-tuned.": down})
    with pytest.raises(aspects.ModelUnavailable):
        aspects.label_item("1", store=store, chroma=chroma, ask=ask)
    assert store.aspects(["1:0", "2:0", "1:1"]) == {"1:0": "method"}


def test_a_fallback_answer_is_kept_as_a_fallback(world):
    chroma, store = world
    seed(chroma, store)
    _, ask = recorder({"Accuracy rose.": Result("finding", "fallback", "timeout")})
    aspects.label_item("1", store=store, chroma=chroma, ask=ask)
    assert store.aspects(["1:1"]) == {"1:1": "finding"}


def test_a_link_is_about_an_aspect_when_both_its_passages_are():
    labels = {"a": "method", "b": "method", "c": "finding", "n": "none", "m": "none"}
    assert aspects.aspect_of_pair(labels, "a", "b") == "method"
    assert aspects.aspect_of_pair(labels, "a", "c") is None
    assert aspects.aspect_of_pair(labels, "n", "m") is None
    assert aspects.aspect_of_pair(labels, "a", "missing") is None


def test_similar_reasons_carry_their_aspect_in_the_list_the_link_and_the_map(world):
    chroma, store = world
    seed(chroma, store)
    for chunk, aspect in [("1:0", "method"), ("2:0", "method"), ("1:1", "finding"), ("2:1", "data")]:
        store.set_aspect(chunk, aspect, "model")
    service = GraphService(chroma, store)
    reasons = service.for_item("1")["groups"][0]["rows"][0]["reasons"]
    assert {(r["a"]["id"], r["aspect"]) for r in reasons} == {("1:0", "method"), ("1:1", None)}
    assert {r["aspect"] for r in service.link("1", "2")["reasons"]} == {"method", None}
    assert {r["aspect"] for r in service.map(["1", "2"])["links"][0]["reasons"]} == {"method", None}


def test_deleting_a_paper_removes_its_aspects_and_cells(world):
    chroma, store = world
    seed(chroma, store)
    store.set_aspect("1:0", "method", "model")
    store.set_aspect("2:0", "method", "model")
    store.set_cell("2", "method", "2:0", "model")
    store.set_running_steps(["aspects"])
    chroma.delete_item("2")
    assert store.aspects(["1:0", "2:0"]) == {"1:0": "method"} and store.cells(["2"]) == {}
    assert store.running_steps() == ["aspects"]


def test_a_stand_in_label_is_asked_again_and_leaves_the_paper_unfinished(world):
    chroma, store = world
    seed(chroma, store)
    asked, ask = recorder({"Accuracy rose.": Result("finding", "fallback", "timeout")})
    assert aspects.label_item("1", store=store, chroma=chroma, ask=ask) is False
    assert aspects.count_unlabelled(store, ["1"]) == 1
    asked2, ask2 = recorder()
    assert aspects.label_item("1", store=store, chroma=chroma, ask=ask2) is True
    assert asked2 == ["Accuracy rose."] and store.aspects(["1:1"]) == {"1:1": "finding"}


CANDIDATES = [{"id": "1:1", "text": "Accuracy rose.", "section": "Results", "page": 2},
              {"id": "1:0", "text": "We fine-tune BERT.", "section": "Method", "page": 1}]


def test_fill_cells_keeps_the_picked_passage_or_no_passage(world):
    chroma, store = world
    seed(chroma, store)
    searched = []
    picks = {"method": Result(2, "model"), "finding": Result(0, "model"), "data": Result(0, "fallback", "no_model")}
    aspects.fill_cells("1", ["method", "finding", "data"], store=store,
                       candidates=lambda item_id, phrase: searched.append(phrase) or CANDIDATES,
                       ask=lambda job, data: picks[data["aspect"]], wait=lambda: None)
    assert searched == [aspects.SEARCH_PHRASES[a] for a in ("method", "finding", "data")]
    assert store.cells(["1"]) == {"1": {"method": ("1:0", "model"), "finding": ("", "model"), "data": ("", "no_model")}}


def test_fill_cells_stops_when_the_model_stops(world):
    chroma, store = world
    seed(chroma, store)
    down = Result(0, "fallback", "provider_error: ConnectionError: refused")
    with pytest.raises(aspects.ModelUnavailable):
        aspects.fill_cells("1", ["method"], store=store, candidates=lambda i, p: CANDIDATES,
                           ask=lambda job, data: down, wait=lambda: None)
    assert store.cells(["1"]) == {}


def test_compare_rows_give_each_paper_its_passages_and_what_is_left_to_do(world):
    chroma, store = world
    seed(chroma, store)
    store.set_cell("1", "method", "1:0", "model")
    store.set_cell("1", "finding", "", "model")
    store.set_cell("2", "method", "2:0", "no_model")
    out = aspects.compare_rows(["1", "2", "404"], ["method", "finding"], store=store, chroma=chroma, model_ready=True)
    assert out["columns"] == ["method", "finding"] and out["total"] == 2
    one = out["rows"][0]
    assert one["paper"] == {"item_id": "1", "item_key": "KEY1", "group_id": None, "title": "Paper 1", "year": 2020, "authors": []}
    assert one["cells"]["method"] == {"passage": {"id": "1:0", "text": "We fine-tune BERT.", "page": 1, "section": "Method"}, "source": "model"}
    assert one["cells"]["finding"] == {"passage": None, "source": "model"}
    assert out["rows"][1]["cells"]["finding"] is None
    assert out["missing"] == {"2": ["method", "finding"]}
    later = aspects.compare_rows(["2"], ["method", "finding"], store=store, chroma=chroma, model_ready=False)
    assert later["missing"] == {"2": ["finding"]} and later["rows"][0]["cells"]["method"]["passage"]["id"] == "2:0"


def test_compare_rows_stop_at_the_limit(world, monkeypatch):
    chroma, store = world
    seed(chroma, store)
    monkeypatch.setattr(aspects, "COMPARE_LIMIT", 1)
    out = aspects.compare_rows(["2", "1"], ["method"], store=store, chroma=chroma, model_ready=True)
    assert [r["paper"]["item_id"] for r in out["rows"]] == ["2"] and out["total"] == 2


def test_aspect_candidates_search_one_paper_and_keep_its_passage_ids():
    from backend.interface import ZoteroChatbot
    bot = ZoteroChatbot.__new__(ZoteroChatbot)
    bot._search_and_rerank = Mock(return_value=(
        ["Our model is a CRF.", "We report F1."],
        [{"item_id": "7", "chunk_idx": 2, "page": 3, "section": "Method"}, {"item_id": "7", "chunk_idx": 4, "page": 0, "section": ""}],
        [2.0, 1.0], False))
    assert bot.aspect_candidates("7", "the method") == [
        {"id": "7:2", "text": "Our model is a CRF.", "section": "Method", "page": 3},
        {"id": "7:4", "text": "We report F1.", "section": "", "page": None}]
    where = {"item_id": {"$in": ["7"]}}
    bot._search_and_rerank.assert_called_once_with("the method", where=where, k=20, rerank_top_k=5,
                                                   fallback_where=where, scoped_per_item=20)
