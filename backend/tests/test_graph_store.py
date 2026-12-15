import numpy as np
import pytest

from backend.graph.store import GraphStore, ItemFacts, Link, Mention, ReviewPair
from backend.vector_db import ChromaClient


@pytest.fixture
def client(tmp_path):
    return ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model")


@pytest.fixture
def store(client):
    return GraphStore(client.fts_path)


def test_links_are_found_from_either_end(store):
    store.replace_links("1", "cites", [Link("1", "2", "cites", a_chunk="1:4", detail="Smith 2020.")])
    assert store.links_for("1") == [Link("1", "2", "cites", "1:4", "", 0.0, "Smith 2020.")]
    assert [l.a for l in store.links_for("2")] == ["1"]
    assert store.links_for("2", kinds=["similar"]) == []


def test_replace_links_touches_only_that_items_own_rows(store):
    store.replace_links("1", "similar", [Link("1", "2", "similar", "1:0", "2:0", 0.9)])
    store.replace_links("2", "similar", [Link("2", "1", "similar", "2:0", "1:0", 0.9)])
    store.replace_links("1", "similar", [])
    assert [(l.a, l.b) for l in store.links_for("1")] == [("2", "1")]


def test_links_among_needs_both_ends_in_the_set(store):
    store.add_links([Link("1", "2", "cites"), Link("2", "3", "cites")])
    assert [(l.a, l.b) for l in store.links_among(["1", "2"])] == [("1", "2")]


def test_reference_text_and_who_cites_a_title_or_doi(store):
    store.set_reference_text("1", "Hochreiter (1997). Long short-term memory. doi:10.1162/NECO.1997.9.8.1735")
    store.set_reference_text("2", "")
    assert store.items_citing(title_norm="long short term memory") == ["1"]
    assert store.items_citing(doi="10.1162/neco.1997.9.8.1735") == ["1"]
    assert store.items_citing(title_norm="short term") == ["1"]
    assert store.reference_text("2") == "" and store.reference_text("3") is None
    assert store.count_references() == 2


def test_nearest_items_ranks_by_cosine_and_leaves_out_the_item_itself(store):
    store.set_item_vector("1", np.array([1.0, 0.0]))
    store.set_item_vector("2", np.array([0.9, 0.1]))
    store.set_item_vector("3", np.array([0.0, 1.0]))
    near = store.nearest_items("1", k=2)
    assert [item for item, _ in near] == ["2", "3"] and near[0][1] > 0.98
    assert store.nearest_items("missing", k=2) == []
    assert store.has_item_vector("3") and not store.has_item_vector("4")


def test_facts_round_trip_and_default_to_empty(store):
    facts = ItemFacts("1", item_key="ABCD1234", group_id=555, title="T", year=2020, doi="10.1/x",
                      tags=["nlp", "bert"], collections=["Thesis"], authors=[("Smith", "J"), ("Lee", "K")], related=["2"])
    store.set_facts(facts)
    assert store.facts(["1", "9"]) == {"1": facts}
    assert list(store.facts()) == ["1"]


def test_progress_is_per_item_and_step(store):
    store.mark_done("1", "citations")
    assert store.pending("citations", ["2", "1", "3"]) == ["2", "3"]
    assert store.pending("similar", ["1"]) == ["1"]
    assert store.count_done("citations") == 1
    store.mark_done("1", "similar")
    store.unmark("1", "citations")
    assert store.pending("citations", ["1"]) == ["1"] and store.pending("similar", ["1"]) == []


def test_deleting_an_item_from_the_index_removes_its_connection_rows(client, store):
    client.add_chunks(ids=["1:0"], documents=["text"], metadatas=[{"item_id": "1", "chunk_idx": 0}],
                      embeddings=[[0.1, 0.2, 0.3, 0.4]])
    store.set_reference_text("1", "refs")
    store.replace_links("1", "cites", [Link("1", "2", "cites")])
    store.add_links([Link("3", "1", "cites")])
    store.set_item_vector("1", np.array([1.0, 0.0]))
    store.set_facts(ItemFacts("1"))
    store.mark_done("1", "citations")
    client.delete_item("1")
    assert store.reference_text("1") is None and store.links_for("1") == []
    assert store.facts(["1"]) == {} and not store.has_item_vector("1")
    assert store.pending("citations", ["1"]) == ["1"]


def mention(item_id, wording, kind="method", **kw):
    return Mention(item_id, kind, wording, item_key=f"KEY{item_id}", surface=wording, chunk_id=f"{item_id}:0",
                   start=0, end=len(wording), role="uses", **kw)


def test_mentions_are_replaced_per_paper_and_keep_their_vectors(store):
    store.replace_mentions("1", [mention("1", "bert", vector=np.array([1.0, 0.0]))])
    store.replace_mentions("1", [mention("1", "lstm")])
    assert [(m.item_id, m.wording, m.vector) for m in store.mentions()] == [("1", "lstm", None)]
    store.replace_mentions("2", [mention("2", "bert", vector=np.array([3.0, 4.0]))])
    assert np.allclose(store.mentions(kinds=["method"], item_ids=["2"])[0].vector, [0.6, 0.8])
    assert store.mentions(kinds=["dataset"]) == []


def test_groups_are_assigned_and_broader_links_kept(store):
    store.replace_mentions("1", [mention("1", "bert")])
    store.replace_mentions("2", [mention("2", "fine tuning")])
    g1, g2 = store.new_group("method"), store.new_group("method")
    store.assign_groups({("1", "method", "bert"): g1, ("2", "method", "fine tuning"): g2})
    store.set_broader(g1, g2)
    assert {m.wording: m.group_id for m in store.mentions()} == {"bert": g1, "fine tuning": g2}
    assert store.broader_links() == {g1: g2} and store.group_kinds() == {g1: "method", g2: "method"}
    store.clear_groups("method")
    assert {m.group_id for m in store.mentions()} == {None} and store.broader_links() == {} and store.group_kinds() == {}


def test_review_pairs_are_listed_and_taken_once(store):
    store.add_review([ReviewPair(0, "method", "1", "bilstm crf", "2", "lstm", 0.79)])
    [pair] = store.review_pairs()
    assert (pair.kind, pair.a_item, pair.b_wording) == ("method", "1", "lstm") and pair.review_id > 0
    assert store.take_review(pair.review_id) == pair and store.take_review(pair.review_id) is None


def test_forget_clears_one_steps_progress(store):
    store.mark_done("1", "things")
    store.mark_done("1", "citations")
    store.forget("things")
    assert store.pending("things", ["1"]) == ["1"] and store.pending("citations", ["1"]) == []


def test_replacing_only_some_kinds_keeps_the_others_and_their_review_pairs(store):
    store.replace_mentions("1", [mention("1", "bert"), mention("1", "squad", kind="dataset")])
    store.add_review([ReviewPair(0, "method", "1", "bert", "2", "lstm", 0.8),
                      ReviewPair(0, "dataset", "1", "squad", "2", "squad v2", 0.8)])
    store.replace_mentions("1", [mention("1", "gpt")], kinds=["method"])
    assert [(m.kind, m.wording) for m in store.mentions()] == [("dataset", "squad"), ("method", "gpt")]
    assert [p.kind for p in store.review_pairs()] == ["dataset"]


def test_deleting_an_item_removes_its_mentions_review_pairs_and_empty_groups(client, store):
    client.add_chunks(ids=["1:0"], documents=["text"], metadatas=[{"item_id": "1", "chunk_idx": 0}],
                      embeddings=[[0.1, 0.2, 0.3, 0.4]])
    store.replace_mentions("1", [mention("1", "bert"), mention("1", "lstm")])
    store.replace_mentions("2", [mention("2", "bert")])
    shared, alone = store.new_group("method"), store.new_group("method")
    store.assign_groups({("1", "method", "bert"): shared, ("2", "method", "bert"): shared, ("1", "method", "lstm"): alone})
    store.set_broader(shared, alone)
    store.add_review([ReviewPair(0, "method", "2", "bert", "1", "lstm", 0.8)])
    client.delete_item("1")
    assert [(m.item_id, m.group_id) for m in store.mentions()] == [("2", shared)]
    assert store.review_pairs() == [] and store.group_kinds() == {shared: "method"}
    assert store.broader_links() == {}


def test_a_kinds_groups_are_replaced_in_one_transaction_and_a_failure_keeps_the_old_ones(store):
    store.replace_mentions("1", [mention("1", "bert"), mention("1", "squad", kind="dataset")])
    store.replace_mentions("2", [mention("2", "fine tuning")])
    old = store.new_group("method")
    store.assign_groups({("1", "method", "bert"): old, ("2", "method", "fine tuning"): old})
    store.add_review([ReviewPair(0, "method", "1", "bert", "2", "fine tuning", 0.8)])
    bert, tuning = (mention(i, w) for i, w in (("1", "bert"), ("2", "fine tuning")))
    store.replace_kind_groups("method", [[bert], [tuning]], [(0, 1)], [ReviewPair(0, "method", "1", "bert", "2", "fine tuning", 0.7)])
    groups = {m.wording: m.group_id for m in store.mentions(kinds=["method"])}
    assert groups["bert"] != groups["fine tuning"] and set(store.group_kinds()) == set(groups.values())
    assert store.broader_links() == {groups["bert"]: groups["fine tuning"]} and [p.score for p in store.review_pairs()] == [0.7]
    kept = (groups, store.broader_links(), store.review_pairs())
    with pytest.raises(Exception):  # a review pair that cannot be written, after the groups were
        store.replace_kind_groups("method", [[bert, tuning]], [], [ReviewPair(0, "method", None, "x", "2", "y", 0.7)])
    assert ({m.wording: m.group_id for m in store.mentions(kinds=["method"])}, store.broader_links(), store.review_pairs()) == kept


def test_mentions_can_be_read_without_their_vectors(store):
    store.replace_mentions("1", [mention("1", "bert", vector=np.array([1.0, 0.0]))])
    assert store.mentions(vectors=False)[0].vector is None and store.mentions()[0].vector is not None
