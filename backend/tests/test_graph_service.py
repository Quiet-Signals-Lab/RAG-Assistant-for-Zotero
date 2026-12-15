import pytest

from backend.graph.corrections import Corrections
from backend.graph.service import GraphService
from backend.graph.store import GraphStore, ItemFacts, Link, Work
from backend.vector_db import ChromaClient


@pytest.fixture
def world(tmp_path):
    chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model")
    store = GraphStore(chroma.fts_path)
    return chroma, store, GraphService(chroma, store)


def paper(chroma, store, item_id, passages=("text",), **facts):
    chroma.add_chunks(
        ids=[f"{item_id}:{i}" for i in range(len(passages))], documents=list(passages),
        metadatas=[{"item_id": item_id, "chunk_idx": i, "page": i + 1, "section": "Method"} for i in range(len(passages))],
        embeddings=[[1.0, 0.0, 0.0, 0.0]] * len(passages))
    store.set_facts(ItemFacts(item_id, item_key=f"KEY{item_id}", title=f"Paper {item_id}", **facts))


def seed_three(chroma, store):
    paper(chroma, store, "1", ("LSTMs are recurrent.",), year=1997, tags=["bert"], authors=[("Hochreiter", "S")])
    paper(chroma, store, "2", ("Recurrent models such as LSTMs [11] remain strong.", "We fine-tune."), year=2020, tags=["bert"])
    paper(chroma, store, "3", ("We also fine-tune.",), year=2021, tags=["other"])
    store.replace_links("2", "cites", [Link("2", "1", "cites", a_chunk="2:0", detail="[11] Hochreiter. Long short-term memory.")])
    store.replace_links("2", "similar", [Link("2", "3", "similar", "2:1", "3:0", 0.91)])
    store.replace_links("3", "similar", [Link("3", "2", "similar", "3:0", "2:1", 0.91)])


def test_for_item_groups_connected_papers_by_reason_with_passages(world):
    chroma, store, service = world
    seed_three(chroma, store)
    out = service.for_item("2")
    assert out["item"] == {"item_id": "2", "item_key": "KEY2", "group_id": None, "title": "Paper 2", "year": 2020, "authors": []}
    assert [g["kind"] for g in out["groups"]] == ["cites", "similar", "tag"]
    cites = out["groups"][0]["rows"][0]
    assert cites["paper"]["item_id"] == "1" and cites["paper"]["authors"] == ["Hochreiter, S."]
    assert cites["reasons"][0]["direction"] == "out" and cites["reasons"][0]["b"] is None
    assert cites["reasons"][0]["a"] == {"id": "2:0", "text": "Recurrent models such as LSTMs [11] remain strong.", "page": 1, "section": "Method"}
    similar = out["groups"][1]["rows"]
    assert len(similar) == 1 and len(similar[0]["reasons"]) == 1
    assert (similar[0]["reasons"][0]["a"]["id"], similar[0]["reasons"][0]["b"]["id"]) == ("2:1", "3:0")
    assert out["groups"][2]["rows"][0]["reasons"][0]["detail"] == "bert"


def test_the_cited_paper_sees_the_citation_as_incoming(world):
    chroma, store, service = world
    seed_three(chroma, store)
    reason = service.for_item("1")["groups"][0]["rows"][0]["reasons"][0]
    assert reason["direction"] == "in" and reason["a"] is None and reason["b"]["id"] == "2:0"


def test_not_connected_hides_that_one_reason_only(world):
    chroma, store, service = world
    seed_three(chroma, store)
    saved = {}
    service.corrections = Corrections(load=lambda: saved.get("s", {}), save=lambda s: saved.update(s=s) or True)
    service.corrections.add("not_connected", {"a_key": "KEY2", "b_key": "KEY1", "link": "cites"})
    assert [g["kind"] for g in service.for_item("2")["groups"]] == ["similar", "tag"]


def test_a_tag_on_more_than_thirty_papers_links_nothing(world):
    chroma, store, service = world
    for n in range(31):
        paper(chroma, store, str(n), tags=["to-read"])
    assert service.for_item("0")["groups"] == []
    assert service.map(["0", "1"])["links"] == []
    assert service.map(["0", "1"])["shared"] == [{"kind": "tag", "name": "to-read", "item_ids": ["0", "1"]}]


def test_map_from_one_paper_stops_at_sixty_and_keeps_the_seed_first(world):
    chroma, store, service = world
    for n in range(71):
        paper(chroma, store, str(n), year=2000 + n % 20)
    store.replace_links("0", "similar", [Link("0", str(n), "similar", "0:0", f"{n}:0", 1 - n / 100) for n in range(1, 71)])
    out = service.map(["0"])
    assert len(out["papers"]) == 60 and out["papers"][0]["item_id"] == "0" and out["papers"][0]["seed"] is True
    assert out["papers"][1]["item_id"] == "1" and (out["total"], out["limit"]) == (71, 60)
    assert service.map(["0"], limit=500)["limit"] == 60


def test_map_from_a_set_shows_those_papers_and_the_links_among_them(world):
    chroma, store, service = world
    seed_three(chroma, store)
    out = service.map(["1", "2"])
    assert [p["item_id"] for p in out["papers"]] == ["1", "2"] and all(p["seed"] for p in out["papers"])
    assert len(out["links"]) == 1 and {out["links"][0]["a"], out["links"][0]["b"]} == {"1", "2"}
    assert {r["kind"] for r in out["links"][0]["reasons"]} == {"cites", "tag"}
    assert out["shared"] == [{"kind": "tag", "name": "bert", "item_ids": ["1", "2"]}]
    assert out["papers"][0]["attributes"] == [{"kind": "author", "name": "Hochreiter, S."}, {"kind": "tag", "name": "bert"}]


def test_filters_narrow_the_connected_papers_but_never_the_seed(world):
    chroma, store, service = world
    seed_three(chroma, store)
    assert [p["item_id"] for p in service.map(["2"], year_from=2021)["papers"]] == ["2", "3"]
    assert [p["item_id"] for p in service.map(["2"], kinds=["cites"])["papers"]] == ["2", "1"]
    assert [p["item_id"] for p in service.map(["1", "2"], expand="2")["papers"]] == ["1", "2", "3"]


def test_link_gives_every_reason_with_its_passages(world):
    chroma, store, service = world
    seed_three(chroma, store)
    out = service.link("2", "3")
    assert (out["a"]["item_id"], out["b"]["item_id"]) == ("2", "3")
    assert [(r["kind"], r["a"]["id"], r["b"]["id"]) for r in out["reasons"]] == [("similar", "2:1", "3:0")]


def test_an_unknown_paper_is_a_key_error(world):
    with pytest.raises(KeyError):
        world[2].for_item("404")


def test_a_list_leaves_out_papers_the_store_does_not_have_and_counts_them(world):
    chroma, store, service = world
    seed_three(chroma, store)
    out = service.map(["1", "404", "2", "405"])
    assert [p["item_id"] for p in out["papers"]] == ["1", "2"] and out["missing"] == 2
    one = service.map(["1", "404"])
    # a list never grows into a one-paper map's neighbours just because the others were missing
    assert [p["item_id"] for p in one["papers"]] == ["1"] and one["missing"] == 1
    assert service.map(["1", "2"])["missing"] == 0
    with pytest.raises(KeyError):
        service.map(["404", "405"])
    with pytest.raises(KeyError):
        service.map(["404"])
    with pytest.raises(KeyError):
        service.map(["1", "2"], expand="404")


def test_linked_counts_citations_each_way_and_leaves_out_similar_passages_and_tags(world):
    chroma, store, service = world
    seed_three(chroma, store)  # 2 cites 1; 2 and 3 are only similar; 1 and 2 share a tag
    paper(chroma, store, "4", year=2022)
    store.replace_links("4", "cites", [Link("4", "1", "cites", a_chunk="4:0"), Link("4", "2", "cites", a_chunk="4:0")])
    assert service.linked(["2"]) == {"1": {"cited_by": 1, "cites": 0, "shared": 0, "of": 1},
                                     "4": {"cited_by": 0, "cites": 1, "shared": 0, "of": 1}}
    # the paper linked to more of the seeds comes first; seeds and excluded papers are never returned
    assert list(service.linked(["1", "2"])) == ["4"] and service.linked(["1", "2"])["4"]["cites"] == 2
    assert service.linked(["2"], exclude=["4"]).keys() == {"1"}
    assert service.linked(["99"]) == {}


def test_a_paper_much_of_the_library_cites_is_linked_only_through_two_of_the_seeds(world):
    chroma, store, service = world
    seed_three(chroma, store)  # 2 cites 1
    for n in range(10, 42):
        paper(chroma, store, str(n))
        store.replace_links(str(n), "cites", [Link(str(n), "1", "cites", a_chunk=f"{n}:0")])
    assert "1" not in service.linked(["2"])
    assert service.linked(["2", "10"])["1"]["cited_by"] == 2


def cite_same_works(store, *papers, titles=("Gaussian processes for machine learning", "Pixel recurrent neural networks")):
    store.replace_works([Work(t.lower(), t, "", list(papers)) for t in titles])


def test_papers_citing_two_of_the_same_works_are_a_group_naming_them(world):
    chroma, store, service = world
    seed_three(chroma, store)
    cite_same_works(store, "1", "3")
    out = service.for_item("3")
    assert [g["kind"] for g in out["groups"]] == ["works", "similar"]
    row = out["groups"][0]["rows"][0]
    assert row["paper"]["item_id"] == "1" and [r["detail"] for r in row["reasons"]] == [
        "Gaussian processes for machine learning", "Pixel recurrent neural networks"]
    assert row["reasons"][0]["a"] is None and row["reasons"][0]["b"] is None
    assert service.link("3", "1")["reasons"][0]["kind"] == "works"


def test_one_shared_work_connects_nothing(world):
    chroma, store, service = world
    seed_three(chroma, store)
    cite_same_works(store, "1", "3", titles=("Gaussian processes for machine learning",))
    assert [g["kind"] for g in service.for_item("3")["groups"]] == ["similar"]


def test_shared_works_are_left_out_of_a_map_unless_asked_for(world):
    chroma, store, service = world
    seed_three(chroma, store)
    cite_same_works(store, "1", "3")
    assert service.map(["1", "3"])["links"] == []
    links = service.map(["1", "3"], kinds=["works"])["links"]
    assert [r["kind"] for r in links[0]["reasons"]] == ["works", "works"]


def test_not_connected_hides_the_shared_works(world):
    chroma, store, service = world
    seed_three(chroma, store)
    cite_same_works(store, "1", "3")
    saved = {}
    service.corrections = Corrections(load=lambda: saved.get("s", {}), save=lambda s: saved.update(s=s) or True)
    service.corrections.add("not_connected", {"a_key": "KEY3", "b_key": "KEY1", "link": "works"})
    assert "works" not in [g["kind"] for g in service.for_item("3")["groups"]]


def test_shared_works_alone_do_not_make_linked_propose_a_paper(world):
    chroma, store, service = world
    seed_three(chroma, store)
    cite_same_works(store, "1", "3")
    assert service.linked(["3"]) == {}


def test_citing_passages_are_the_passages_where_another_paper_cites_one(world):
    chroma, store, service = world
    seed_three(chroma, store)
    assert service.citing_passages(["1"]) == ["2:0"]  # paper 2 cites paper 1 in its passage 2:0
    assert service.citing_passages(["2"]) == []  # paper 2 only cites others
    store.replace_links("2", "cites", [Link("2", "1", "cites", a_chunk="")])
    assert service.citing_passages(["1"]) == []  # a citation without its passage gives nothing


def test_citing_passages_take_at_most_per_item_for_each_paper(world):
    chroma, store, service = world
    paper(chroma, store, "1", ("x",))
    for n in range(2, 6):
        paper(chroma, store, str(n), (f"cites one {n}",))
        store.replace_links(str(n), "cites", [Link(str(n), "1", "cites", a_chunk=f"{n}:0")])
    assert len(service.citing_passages(["1"], per_item=2)) == 2
    assert set(service.citing_passages(["1"])) == {"2:0", "3:0", "4:0", "5:0"}


def test_citing_passages_leave_out_a_citation_the_reader_marked_not_connected(world):
    chroma, store, service = world
    seed_three(chroma, store)
    saved = {}
    service.corrections = Corrections(load=lambda: saved.get("s", {}), save=lambda s: saved.update(s=s) or True)
    service.corrections.add("not_connected", {"a_key": "KEY2", "b_key": "KEY1", "link": "cites"})
    assert service.citing_passages(["1"]) == []
