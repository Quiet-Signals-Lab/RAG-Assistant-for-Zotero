import threading
import time

import numpy as np
import pytest

import backend.graph.things as things
from backend.clerk import Result
from backend.graph.aspects import ModelUnavailable
from backend.graph.corrections import Corrections
from backend.graph.store import GraphStore, ItemFacts, Mention
from backend.vector_db import ChromaClient

TEXTS = {
    "1": "We use fine-tuned BERT for propaganda detection, with Michel Foucault as a starting point.",
    "2": "We use BERT fine-tuning on news articles, using the Adam optimizer.",
    "3": "We use an LSTM tagger and follow Michel Foucault.",
}
VECTORS = {"fine-tuned BERT": [1, 0, 0], "BERT fine-tuning": [0.98, 0.2, 0], "LSTM tagger": [0, 1, 0],
           "Adam optimizer": [0, 0, 1], "Transformer models": [0.99, 0.1, 0]}


def ref(key, w):
    return {"item_key": key, "kind": "method", "wording": w}


def add_paper(chroma, store, item_id, text):
    chroma.add_chunks(ids=[f"{item_id}:0"], documents=[text], embeddings=[[0.1, 0.2, 0.3, 0.4]],
                      metadatas=[{"item_id": item_id, "chunk_idx": 0, "page": 2, "section": "Method"}])
    store.set_facts(ItemFacts(item_id, item_key=f"KEY{item_id}", title=f"Paper {item_id}"))


@pytest.fixture
def world(tmp_path):
    chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model")
    store = GraphStore(chroma.fts_path)
    for item_id, text in TEXTS.items():
        add_paper(chroma, store, item_id, text)
    calls = []
    answers = {"same_thing": lambda d: [o["id"] for o in d["others"]], "kind_of": lambda d: 0}

    def ask(job, data):
        calls.append(job.name)
        if job.name == "pick_mentions":
            return Result([{"surface": c, "kind": "person" if "Foucault" in c else "method", "role": "uses"}
                           for c in data["candidates"]], "model")
        if job.name == "describe_mention":
            return Result(data["phrase"], "model")
        out = answers[job.name](data)
        return out if isinstance(out, Result) else Result(out, "model")

    saved = {}
    corrections = Corrections(load=lambda: saved.get("s", {}), save=lambda s: saved.update(s=s) or True)
    embed = lambda texts: [np.array(next(v for k, v in VECTORS.items() if t.startswith(k)), dtype=float) for t in texts]
    builder = things.ThingBuilder(chroma, store, ask, corrections=lambda: corrections, embed=embed)
    builder.look_for = {"methods": True, "data": True, "sources": True}
    return chroma, store, builder, calls, answers, corrections


def build_all(builder):
    for item_id in TEXTS:
        builder.build_item(item_id)


def groups(store):
    out = {}
    for m in store.mentions():
        out.setdefault(m.group_id, []).append((m.item_id, m.wording))
    return sorted(sorted(g) for g in out.values())


def test_wordings_the_model_confirms_join_and_identical_ones_need_no_check(world):
    _, store, builder, calls, _, _ = world
    build_all(builder)
    assert groups(store) == [[("1", "fine tuned bert"), ("2", "bert fine tuning")],
                             [("1", "michel foucault"), ("3", "michel foucault")],
                             [("2", "adam optimizer")], [("3", "lstm tagger")]]
    assert (calls.count("pick_mentions"), calls.count("describe_mention"), calls.count("same_thing")) == (3, 4, 1)
    assert "kind_of" not in calls
    m = next(m for m in store.mentions() if m.wording == "bert fine tuning")
    assert TEXTS["2"][m.start:m.end] == "BERT fine-tuning" and m.chunk_id == "2:0" and m.role == "uses"


def test_a_wording_the_model_rejects_stays_apart(world):
    _, store, builder, _, answers, _ = world
    answers["same_thing"] = lambda d: []
    build_all(builder)
    assert [("1", "fine tuned bert")] in groups(store) and [("2", "bert fine tuning")] in groups(store)


def test_without_a_working_model_nothing_is_written_and_the_build_stops(world):
    _, store, builder, _, _, _ = world
    builder.ask = lambda job, data: Result([], "fallback", "provider_error: ConnectError")
    with pytest.raises(ModelUnavailable):
        builder.build_item("1")
    assert store.mentions() == []


def test_a_stand_in_same_thing_answer_is_not_a_no(world):
    _, store, builder, _, answers, _ = world
    answers["same_thing"] = lambda d: Result([], "fallback", "timeout")
    assert builder.build_item("1") is True
    assert builder.build_item("2") is False
    assert {m.wording: m.group_id for m in store.mentions(item_ids=["2"])}["bert fine tuning"] is None


def test_passages_per_paper_are_capped_and_look_for_sets_the_kinds(world):
    chroma, store, builder, _, _, _ = world
    chroma.add_chunks(ids=[f"9:{i}" for i in range(9)], documents=[f"We use Model{i}X here." for i in range(9)],
                      metadatas=[{"item_id": "9", "chunk_idx": i} for i in range(9)], embeddings=[[0.1, 0.2, 0.3, 0.4]] * 9)
    store.set_facts(ItemFacts("9", item_key="KEY9"))
    seen = []
    builder.ask = lambda job, data: (seen.append(data["kinds"]), Result([], "model"))[1]
    builder.look_for = {"methods": True, "data": False, "sources": False}
    builder.build_item("9")
    assert len(seen) == things.PASSAGES_PER_PAPER and seen[0] == ["method", "problem"]


def test_turning_a_group_off_keeps_its_mentions(world):
    _, store, builder, _, _, _ = world
    build_all(builder)
    builder.look_for = {"methods": True, "data": True, "sources": False}
    builder.build_item("1")
    assert [("1", "michel foucault"), ("3", "michel foucault")] in groups(store)
    assert [("1", "fine tuned bert"), ("2", "bert fine tuning")] in groups(store)


def test_a_pair_just_under_the_threshold_goes_to_review(world, monkeypatch):
    _, store, builder, calls, _, _ = world
    monkeypatch.setitem(VECTORS, "BERT fine-tuning", [0.788, 0.616, 0])
    build_all(builder)
    [pair] = store.review_pairs()
    assert (pair.kind, pair.a_item, pair.a_wording, pair.b_item, pair.b_wording) == \
        ("method", "2", "bert fine tuning", "1", "fine tuned bert")
    assert "same_thing" not in calls


def test_a_different_correction_keeps_a_new_paper_out(world):
    _, store, builder, calls, _, corrections = world
    corrections.add("different", {"a": [ref("KEY2", "bert fine tuning")], "b": [ref("KEY1", "fine tuned bert")]})
    build_all(builder)
    assert [("2", "bert fine tuning")] in groups(store) and "same_thing" not in calls


def test_a_wording_the_reader_split_in_two_is_placed_by_meaning(world):
    chroma, store, builder, calls, _, _ = world

    def m(i, v):
        return Mention(i, "method", "transformer models", item_key=f"KEY{i}", surface="Transformer models",
                       chunk_id=f"{i}:0", start=0, end=18, role="uses", vector=np.array(v, dtype=float))
    store.replace_mentions("1", [m("1", [1, 0, 0])])
    store.replace_mentions("2", [m("2", [0, 1, 0])])
    g1, g2 = store.new_group("method"), store.new_group("method")
    store.assign_groups({("1", "method", "transformer models"): g1, ("2", "method", "transformer models"): g2})
    add_paper(chroma, store, "4", "We use Transformer models.")
    builder.build_item("4")
    assert {m.item_id: m.group_id for m in store.mentions()}["4"] == g1 and calls.count("same_thing") == 1


def test_a_thing_that_reaches_two_papers_is_asked_what_it_is_a_kind_of(world):
    chroma, store, builder, calls, answers, _ = world
    answers["same_thing"] = lambda d: [o["id"] for o in d["others"]
                                       if ("BERT" in o["surface"]) == ("BERT" in d["anchor"]["surface"])]
    answers["kind_of"] = lambda d: 1
    for item_id in ("5", "6"):
        add_paper(chroma, store, item_id, "We use Transformer models.")
    for item_id in ("1", "2", "5", "6"):
        builder.build_item(item_id)
    group = {m.wording: m.group_id for m in store.mentions()}
    assert store.broader_links() == {group["transformer models"]: group["fine tuned bert"]}
    assert calls.count("kind_of") == 1


def test_regroup_follows_the_readers_corrections(world):
    _, store, builder, _, _, corrections = world
    build_all(builder)
    corrections.add("different", {"a": [ref("KEY2", "bert fine tuning")], "b": [ref("KEY1", "fine tuned bert")]})
    corrections.add("same", {"a": [ref("KEY2", "adam optimizer")], "b": [ref("KEY3", "lstm tagger")]})
    builder.regroup()
    g = groups(store)
    assert [("1", "fine tuned bert")] in g and [("2", "bert fine tuning")] in g
    assert [("2", "adam optimizer"), ("3", "lstm tagger")] in g and builder.regrouping is False


def test_in_a_regroup_only_a_model_answer_removes_a_wording(world):
    _, store, builder, _, answers, _ = world
    build_all(builder)
    bert = [("1", "fine tuned bert"), ("2", "bert fine tuning")]
    answers["same_thing"] = lambda d: Result([], "fallback", "timeout")
    builder.regroup()
    assert bert in groups(store)
    answers["same_thing"] = lambda d: []
    builder.regroup()
    assert [bert[0]] in groups(store) and [bert[1]] in groups(store)


def test_a_regroup_runs_one_at_a_time_and_keeps_its_failure(world):
    _, store, builder, _, answers, _ = world
    build_all(builder)
    before = groups(store)
    go = threading.Event()
    answers["same_thing"] = lambda d: go.wait(5) and Result([], "fallback", "provider_error: ConnectError")
    assert builder.start_regroup() is True
    assert builder.start_regroup() is False and builder.regrouping
    go.set()
    deadline = time.monotonic() + 5
    while builder.regrouping and time.monotonic() < deadline:
        time.sleep(0.01)
    assert builder.error == "provider_error: ConnectError" and groups(store) == before


def test_a_regroup_leaves_a_group_turned_off_untouched(world, monkeypatch):
    _, store, builder, calls, answers, corrections = world
    monkeypatch.setitem(VECTORS, "BERT fine-tuning", [0.788, 0.616, 0])
    build_all(builder)
    before = (groups(store), store.review_pairs())
    assert before[1]
    builder.look_for = {"methods": False, "data": True, "sources": True}
    corrections.add("same", {"a": [ref("KEY2", "bert fine tuning")], "b": [ref("KEY1", "fine tuned bert")]})
    answers["same_thing"] = lambda d: []
    calls.clear()
    builder.regroup()
    assert (groups(store), store.review_pairs()) == before
    assert "same_thing" not in calls and "kind_of" not in calls


def test_a_build_where_every_pick_is_a_stand_in_keeps_the_papers_mentions(world):
    _, store, builder, _, _, _ = world
    assert builder.build_item("1") is True
    before = [(m.wording, m.group_id) for m in store.mentions(item_ids=["1"])]
    assert before
    builder.ask = lambda job, data: Result([], "fallback", "timeout")
    assert builder.build_item("1") is False
    assert [(m.wording, m.group_id) for m in store.mentions(item_ids=["1"])] == before


class SpyLock:
    """A lock that runs `after_first_release` once, right after the first time it is released."""

    def __init__(self):
        self._lock, self.enters, self.after_first_release = threading.Lock(), 0, None

    def __enter__(self):
        self._lock.acquire()
        self.enters += 1

    def __exit__(self, *exc):
        self._lock.release()
        hook, self.after_first_release = self.after_first_release, None
        if hook:
            hook()


def test_a_paper_can_be_built_between_two_kinds_of_a_regroup(world):
    _, store, builder, _, _, _ = world
    build_all(builder)
    builder._lock = lock = SpyLock()
    built = []

    def build_meanwhile():
        t = threading.Thread(target=lambda: built.append(builder.build_item("3")))
        t.start()
        t.join(5)
        assert not t.is_alive()

    lock.after_first_release = build_meanwhile
    enters = lock.enters
    builder.regroup()
    assert built == [True]
    assert lock.enters - enters >= 3  # the paper's build, a lock per kind, and the final prune


def test_a_regroup_clears_the_last_failure(world):
    builder = world[2]
    builder.error = "provider_error: ConnectError"
    builder.regroup()
    assert builder.error == ""


def test_a_failure_while_writing_a_kind_leaves_its_previous_groups(world, monkeypatch):
    _, store, builder, _, _, corrections = world
    build_all(builder)
    before = (groups(store), store.review_pairs())
    corrections.add("different", {"a": [ref("KEY2", "bert fine tuning")], "b": [ref("KEY1", "fine tuned bert")]})

    real = GraphStore.replace_kind_groups

    def broken(self, kind, groups_, broader, review):
        real(self, kind, groups_, broader, [type("P", (), {"kind": kind, "a_item": None, "a_wording": 0, "b_item": 0,
                                                         "b_wording": 0, "score": object()})()])
    monkeypatch.setattr(GraphStore, "replace_kind_groups", broken)
    builder.look_for = {"methods": True, "data": False, "sources": False}
    with pytest.raises(Exception):
        builder.regroup()
    assert (groups(store), store.review_pairs()) == before


def test_stopping_between_kinds_keeps_the_kinds_written_and_leaves_later_ones(world, monkeypatch):
    _, store, builder, _, _, corrections = world
    build_all(builder)
    kinds = list(things.kinds_for(builder.look_for))
    first, later = "method", "person"
    assert kinds.index(first) < kinds.index(later)
    corrections.add("different", {"a": [ref("KEY2", "bert fine tuning")], "b": [ref("KEY1", "fine tuned bert")]})
    corrections.add("different", {"a": [{"item_key": "KEY1", "kind": "person", "wording": "michel foucault"}],
                                  "b": [{"item_key": "KEY3", "kind": "person", "wording": "michel foucault"}]})
    real = GraphStore.replace_kind_groups
    monkeypatch.setattr(GraphStore, "replace_kind_groups",
                        lambda self, *a: (real(self, *a), builder.stop()) and None)
    builder.regroup()
    g = groups(store)
    assert [("1", "fine tuned bert")] in g  # the first kind was regrouped
    assert [("1", "michel foucault"), ("3", "michel foucault")] in g  # the next was not touched
    assert builder.regrouping is False


def test_a_stop_ends_a_regroup_before_its_next_model_call_and_writes_nothing_of_the_kind(world):
    _, store, builder, calls, answers, _ = world
    build_all(builder)
    before = (groups(store), store.review_pairs())
    answers["same_thing"] = lambda d: (builder.stop(), Result([], "model"))[1]
    calls.clear()
    builder.regroup()
    assert (groups(store), store.review_pairs()) == before and "kind_of" not in calls
    assert builder.error == "" and calls.count("same_thing") == 1


def test_a_stop_is_checked_even_when_the_answer_comes_from_the_cache(world):
    _, store, builder, calls, _, _ = world
    build_all(builder)
    builder._stop.set()
    calls.clear()
    with pytest.raises(things.Stopped):
        builder._ask(things.jobs.SAME_THING, {})
    assert calls == []


def test_the_background_regroup_ends_quietly_when_stopped_and_can_be_joined(world):
    _, store, builder, _, answers, _ = world
    build_all(builder)
    inside, go = threading.Event(), threading.Event()

    def answer(d):
        inside.set()
        go.wait(5)
        return Result([o["id"] for o in d["others"]], "model")
    answers["same_thing"] = answer
    assert builder.start_regroup() is True
    assert inside.wait(5)
    builder.stop()
    assert builder.regrouping  # until the thread ends
    go.set()
    builder.wait(5)
    assert builder.regrouping is False and builder.error == ""
    assert builder.start_regroup() is True  # the next regroup is not stopped by the old flag
    builder.wait(5)
    assert builder.error == ""


def test_stop_is_a_no_op_when_no_regroup_runs(world):
    _, _, builder, _, _, _ = world
    builder.stop()
    assert not builder._stop.is_set()


def test_a_wording_whose_stored_members_the_reader_split_is_placed_by_meaning_and_not_joined(world):
    chroma, store, builder, calls, _, corrections = world

    def m(i, v):
        return Mention(i, "method", "transformer", item_key=f"KEY{i}", surface="Transformer",
                       chunk_id=f"{i}:0", start=0, end=11, role="uses", vector=np.array(v, dtype=float))
    store.replace_mentions("1", [m("1", [1, 0, 0])])
    store.replace_mentions("2", [m("2", [0.99, 0.1, 0])])
    g = store.new_group("method")
    store.assign_groups({("1", "method", "transformer"): g, ("2", "method", "transformer"): g})
    corrections.add("different", {"a": [ref("KEY1", "transformer")], "b": [ref("KEY2", "transformer")]})
    add_paper(chroma, store, "4", "We use Transformer models.")
    builder.build_item("4")
    placed = {x.item_id: x.group_id for x in store.mentions()}
    assert calls.count("same_thing") == 1 and "4" in placed
