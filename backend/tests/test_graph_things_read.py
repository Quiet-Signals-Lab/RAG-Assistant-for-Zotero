import pytest

from backend.graph.corrections import Corrections
from backend.graph.service import GraphService
from backend.graph.store import GraphStore, ItemFacts, Link, Mention, ReviewPair
from backend.graph.things import Things, wording
from backend.vector_db import ChromaClient

PAPERS = {"1": ("Lee", 2019, "As a baseline we take BERT, fine-tuned for sentence classification."),
          "2": ("Jurkiewicz", 2020, "Our system is a RoBERTa model fine-tuned with a CRF layer."),
          "3": ("Morio", 2020, "We encode tokens with a BiLSTM-CRF tagger.")}
BERT = "method:KEY1:bert fine tuned"
CRF = "method:KEY2:crf layer"


def ref(key, w, kind="method"):
    return {"item_key": key, "kind": kind, "wording": w}


def mention(i, surface, role="uses", kind="method"):
    text = PAPERS[i][2] if i in PAPERS else surface
    start = max(text.find(surface), 0)
    return Mention(i, kind, wording(surface), item_key=f"KEY{i}", surface=surface, chunk_id=f"{i}:0",
                   start=start, end=start + len(surface), role=role)


def add_paper(chroma, store, i, surname, year, text):
    chroma.add_chunks(ids=[f"{i}:0"], documents=[text], embeddings=[[0.1, 0.2, 0.3, 0.4]],
                      metadatas=[{"item_id": i, "chunk_idx": 0, "page": 3, "section": "Method"}])
    store.set_facts(ItemFacts(i, item_key=f"KEY{i}", title=f"Paper {i}", year=year, authors=[(surname, "A")]))


def seed(chroma, store):
    for i, (surname, year, text) in PAPERS.items():
        add_paper(chroma, store, i, surname, year, text)
    store.replace_mentions("1", [mention("1", "BERT, fine-tuned", role="compares")])
    store.replace_mentions("2", [mention("2", "RoBERTa model fine-tuned"), mention("2", "CRF layer")])
    store.replace_mentions("3", [mention("3", "BiLSTM-CRF tagger")])
    bert, crf, bilstm = (store.new_group("method") for _ in range(3))
    store.assign_groups({("1", "method", "bert fine tuned"): bert, ("2", "method", "roberta model fine tuned"): bert,
                         ("2", "method", "crf layer"): crf, ("3", "method", "bilstm crf tagger"): bilstm})


def make_service(chroma, store, corrections=None):
    service = GraphService(chroma, store)
    service.things = Things(chroma, store)
    saved = {}
    service.corrections = corrections or Corrections(load=lambda: saved.get("s", {}), save=lambda s: saved.update(s=s) or True)
    return service


@pytest.fixture
def world(tmp_path):
    chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model")
    store = GraphStore(chroma.fts_path)
    seed(chroma, store)
    return chroma, store, make_service(chroma, store)


def test_chips_and_a_same_method_group_between_citations_and_similar_passages(world):
    _, store, service = world
    store.replace_links("1", "cites", [Link("1", "3", "cites")])
    store.replace_links("1", "similar", [Link("1", "2", "similar", "1:0", "2:0", 0.9)])
    out = service.for_item("1")
    assert out["things"] == [{"id": BERT, "kind": "method", "name": "BERT, fine-tuned", "papers": 2}]
    assert [g["kind"] for g in out["groups"]] == ["cites", "method", "similar"]
    reason = out["groups"][1]["rows"][0]["reasons"][0]
    assert (reason["kind"], reason["detail"], reason["thing_id"]) == ("method", "BERT, fine-tuned", BERT)
    assert reason["a"]["text"][slice(*reason["a"]["mark"])] == "BERT, fine-tuned"
    assert reason["b"]["text"][slice(*reason["b"]["mark"])] == "RoBERTa model fine-tuned"
    assert (reason["a_wording"], reason["b_wording"]) == ("bert fine tuned", "roberta model fine tuned")
    assert service.for_item("3")["things"] == []


def test_the_thing_page_lists_every_paper_with_its_role_and_marked_passage(world):
    _, _, service = world
    page = service.thing(BERT)
    assert (page["id"], page["kind"], page["name"]) == (BERT, "method", "BERT, fine-tuned")
    assert page["wordings"] == [{"wording": "roberta model fine tuned", "surface": "RoBERTa model fine-tuned", "papers": 1,
                                 "count": 1, "refs": [ref("KEY2", "roberta model fine tuned")]}]
    assert page["named_refs"] == [ref("KEY1", "bert fine tuned")] and page["named_count"] == 1
    assert [(r["paper"]["item_id"], r["role"]) for r in page["papers"]] == [("1", "compares"), ("2", "uses")]
    assert page["papers"][1]["mention"] == ref("KEY2", "roberta model fine tuned")
    assert (page["broader"], page["narrower"], page["others"]) == ([], [], [])
    assert service.thing("method:KEY2:roberta model fine tuned")["id"] == BERT
    with pytest.raises(KeyError):
        service.thing("method:KEY3:bilstm crf tagger")


def test_the_page_names_every_member_of_a_wording_up_to_a_cap(world, monkeypatch):
    _, _, service = world
    monkeypatch.setattr("backend.graph.service.THING_REFS_MAX", 0)
    page = service.thing(BERT)
    assert page["named_refs"] == [] and page["named_count"] == 1
    assert page["wordings"][0]["refs"] == [] and page["wordings"][0]["count"] == 1


def test_not_this_rename_and_undo(world):
    _, _, service = world
    c = service.corrections
    row = c.add("not_this", {"mention": ref("KEY2", "roberta model fine tuned")})
    with pytest.raises(KeyError):
        service.thing(BERT)
    assert service.for_item("1")["things"] == []
    c.undo(row["id"])
    c.add("rename", {"mention": ref("KEY2", "roberta model fine tuned"), "name": "BERT fine-tuning"})
    assert service.thing(BERT)["name"] == "BERT fine-tuning" and len(service.thing(BERT)["wordings"]) == 2
    assert service.for_item("2")["things"][0]["name"] == "BERT fine-tuning"


def test_merge_with_split_off_and_kind_of(world):
    _, _, service = world
    c = service.corrections
    merge = c.add("same", {"a": [ref("KEY3", "bilstm crf tagger")], "b": [ref("KEY2", "crf layer")]})
    crf = service.thing("method:KEY3:bilstm crf tagger")
    assert crf["id"] == CRF and crf["name"] == "CRF layer" and [r["paper"]["item_id"] for r in crf["papers"]] == ["2", "3"]
    assert service.thing(BERT)["others"] == [{"id": CRF, "name": "CRF layer", "papers": 2}]
    c.add("kind_of", {"a": [ref("KEY2", "roberta model fine tuned")], "b": [ref("KEY3", "bilstm crf tagger")]})
    assert service.thing(BERT)["broader"] == [{"id": CRF, "name": "CRF layer"}]
    assert service.thing(CRF)["narrower"] == [{"id": BERT, "name": "BERT, fine-tuned"}]
    c.add("different", {"a": [ref("KEY2", "roberta model fine tuned")], "b": [ref("KEY1", "bert fine tuned")]})
    with pytest.raises(KeyError):
        service.thing(BERT)
    c.undo(merge["id"])
    with pytest.raises(KeyError):
        service.thing(CRF)


def test_not_connected_hides_one_shared_thing_and_keeps_the_chip(world):
    _, _, service = world
    service.corrections.add("not_connected", {"a_key": "KEY2", "b_key": "KEY1", "link": "method",
                                              "a_wording": "roberta model fine tuned", "b_wording": "bert fine tuned"})
    assert service.for_item("1")["groups"] == [] and service.for_item("1")["things"] != []


def test_a_thing_in_more_than_thirty_papers_is_a_chip_but_links_nothing(tmp_path):
    chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model")
    store = GraphStore(chroma.fts_path)
    group = store.new_group("method")
    for n in range(31):
        add_paper(chroma, store, str(n), "Lee", 2020, "We use deep learning.")
        store.replace_mentions(str(n), [mention(str(n), "deep learning")])
        store.assign_groups({(str(n), "method", "deep learning"): group})
    service = make_service(chroma, store)
    out = service.for_item("0")
    assert out["things"][0]["papers"] == 31 and out["groups"] == []
    assert service.map(["0", "1"])["links"] == []
    assert {"kind": "method", "name": "deep learning"} in service.map(["0", "1"])["papers"][0]["attributes"]


def test_kinds_left_out_of_look_for_are_hidden_not_deleted(world):
    _, store, service = world
    group = store.new_group("person")
    for i in ("1", "2"):
        store.replace_mentions(i, [m for m in store.mentions(item_ids=[i])] + [mention(i, "Michel Foucault", kind="person")])
        store.assign_groups({(i, "person", "michel foucault"): group})
    service.things.look_for = {"methods": True, "data": True, "sources": False}
    assert [t["kind"] for t in service.for_item("1")["things"]] == ["method"]
    service.things.look_for = {"methods": True, "data": True, "sources": True}
    assert sorted(t["kind"] for t in service.for_item("1")["things"]) == ["method", "person"]


def test_corrections_survive_a_change_of_embedding_model(tmp_path, world):
    _, _, service = world
    service.corrections.add("rename", {"mention": ref("KEY1", "bert fine tuned"), "name": "BERT fine-tuning"})
    chroma2 = ChromaClient(db_path=str(tmp_path), embedding_model_id="other-model")
    store2 = GraphStore(chroma2.fts_path)
    seed(chroma2, store2)
    assert make_service(chroma2, store2, service.corrections).thing(BERT)["name"] == "BERT fine-tuning"


def test_the_review_list_shows_two_passages_never_the_score_and_an_answer_becomes_a_correction(world):
    _, store, service = world
    store.add_review([ReviewPair(0, "method", "3", "bilstm crf tagger", "2", "crf layer", 0.79),
                      ReviewPair(0, "method", "1", "bert fine tuned", "2", "crf layer", 0.77)])
    service.corrections.add("different", {"a": [ref("KEY1", "bert fine tuned")], "b": [ref("KEY2", "crf layer")]})
    out = service.review()
    assert out["count"] == 1
    [item] = out["items"]
    assert item["kind"] == "method" and "score" not in item and "score" not in item["a"]
    assert item["a"]["passage"]["text"][slice(*item["a"]["passage"]["mark"])] == "BiLSTM-CRF tagger"
    with pytest.raises(ValueError):
        service.answer_review(item["id"], "maybe")
    row = service.answer_review(item["id"], "same")
    assert row["kind"] == "same" and row["a"] == [ref("KEY3", "bilstm crf tagger")] and row["a_label"] == "BiLSTM-CRF tagger in Morio (2020)"
    assert service.review()["count"] == 0 and service.thing(CRF)["papers"]
    with pytest.raises(KeyError):
        service.answer_review(item["id"], "same")


def test_compare_cells_give_each_paper_its_passage_and_things_per_kind(world):
    _, store, service = world
    for i in ("1", "3"):
        store.mark_done(i, "things")
    cells = service.thing_cells(["1", "3", "2"], ["method", "dataset"])
    assert cells["2"] == {"method": None, "dataset": None}  # its things are not worked out yet, which is not "no passage"
    assert cells["1"]["method"]["passage"]["id"] == "1:0" and cells["1"]["method"]["things"] == [{"id": BERT, "name": "BERT, fine-tuned"}]
    assert cells["1"]["method"]["source"] == "things"
    assert cells["3"]["method"]["passage"]["id"] == "3:0" and cells["3"]["method"]["things"] == []
    assert cells["1"]["dataset"] == {"passage": None, "things": [], "source": "things"}


def test_map_lines_and_colour_tag_attributes_carry_shared_things(world):
    _, _, service = world
    out = service.map(["1", "2"])
    assert {"kind": "method", "name": "BERT, fine-tuned"} in out["papers"][0]["attributes"]
    assert {"kind": "method", "name": "BERT, fine-tuned", "item_ids": ["1", "2"]} in out["shared"]
    [link] = out["links"]
    assert [(r["kind"], r["detail"]) for r in link["reasons"]] == [("method", "BERT, fine-tuned")]
    assert (link["reasons"][0]["a_wording"], link["reasons"][0]["b_wording"]) == ("bert fine tuned", "roberta model fine tuned")
    assert "a_chunk" in link["reasons"][0]
    one = service.link("1", "2")["reasons"][0]  # F15: the single link keeps the ids and wordings too
    assert (one["thing_id"], one["a_wording"], one["b_wording"]) == (BERT, "bert fine tuned", "roberta model fine tuned")


def test_a_mention_the_build_has_not_placed_is_no_thing_chip_or_reason(world):
    _, store, service = world
    store.assign_groups({("2", "method", "roberta model fine tuned"): None})
    assert service.for_item("1")["things"] == [] and service.for_item("1")["groups"] == []
    with pytest.raises(KeyError):
        service.thing(BERT)
    assert service.for_item("2")["things"] == []


def test_the_later_correction_wins_when_two_disagree(world):
    _, _, service = world
    c = service.corrections
    c.add("different", {"a": [ref("KEY2", "roberta model fine tuned")], "b": [ref("KEY1", "bert fine tuned")]})
    c.add("same", {"a": [ref("KEY2", "roberta model fine tuned")], "b": [ref("KEY1", "bert fine tuned")]})
    assert service.thing(BERT)["name"] == "BERT, fine-tuned"  # same came last, so they are together again


def test_a_compare_cell_quotes_a_passage_that_names_one_of_its_chips(world):
    chroma, store, service = world
    chroma.add_chunks(ids=["2:1"], documents=["A CRF layer sits on top."], embeddings=[[0.1, 0.2, 0.3, 0.4]],
                      metadatas=[{"item_id": "2", "chunk_idx": 1, "page": 4, "section": "Method"}])
    crf = mention("2", "CRF layer")
    crf.chunk_id = "2:1"  # not shared, and it sorts before the chip's own mention
    store.replace_mentions("2", [mention("2", "RoBERTa model fine-tuned"), crf])
    group = store.new_group("method")
    store.assign_groups({("2", "method", "roberta model fine tuned"): next(m.group_id for m in store.mentions(item_ids=["1"])),
                         ("2", "method", "crf layer"): group})
    store.mark_done("2", "things")
    cell = service.thing_cells(["2"], ["method"])["2"]["method"]
    assert cell["things"] == [{"id": BERT, "name": "BERT, fine-tuned"}] and cell["passage"]["id"] == "2:0"


def test_the_view_reads_no_vectors(world, monkeypatch):
    _, store, service = world
    seen = []
    real = store.mentions
    monkeypatch.setattr(store, "mentions", lambda *a, **k: seen.append(k.get("vectors", True)) or real(*a, **k))
    assert BERT in service.things.view().things
    assert seen == [False]
