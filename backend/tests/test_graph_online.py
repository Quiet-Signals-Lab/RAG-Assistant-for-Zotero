from unittest.mock import Mock

import pytest
import requests

import backend.graph.builder as builder_module
from backend.graph.builder import GraphBuilder
from backend.graph.online import clean_doi, online_links
from backend.graph.store import GraphStore, ItemFacts, Link
from backend.vector_db import ChromaClient

LSTM_DOI = "10.1162/neco.1997.9.8.1735"
REFS = [
    {"title": "Long short-term memory", "year": 1997, "authors": ["S. Hochreiter", "J. Schmidhuber"], "doi": LSTM_DOI},
    {"title": "Deep Learning", "year": 2015, "authors": ["Y. LeCun"], "doi": "10.1038/nature14539"},
    {"title": "Something the library does not hold", "year": 2001, "authors": [], "doi": None},
    {"title": "A study of recurrent baselines for tagging", "year": 2020, "authors": [], "doi": "10.1/two"},
]
REFS_TEXT = "[11] S. Hochreiter and J. Schmidhuber. Long short-term memory. Neural computation, 9(8):1735-1780, 1997."
PAPERS = {
    "1": ("Long Short-Term Memory", 1997, "https://doi.org/10.1162/NECO.1997.9.8.1735", [1, 0, 0, 0]),
    "2": ("A study of recurrent baselines for tagging", 2020, "10.1/two", [0, 1, 0, 0]),
    "3": ("Deep learning", 2016, "", [0, 0, 1, 0]),
}


def test_clean_doi_strips_the_prefix_and_lowercases():
    assert clean_doi("https://doi.org/10.1162/NECO.1997.9.8.1735") == LSTM_DOI
    assert clean_doi("doi: 10.1/X") == "10.1/x" and clean_doi("") == ""


def test_online_links_match_indexed_papers_by_doi_and_never_the_paper_itself():
    facts = {i: ItemFacts(i, title=t, year=y, doi=d) for i, (t, y, d, _) in PAPERS.items()}
    assert online_links("2", REFS, facts) == [Link(
        "2", "1", "cites", detail="Listed by Semantic Scholar: S. Hochreiter, J. Schmidhuber (1997). Long short-term memory.")]


def test_a_title_match_needs_the_year_to_agree_when_both_are_known():
    facts = {"3": ItemFacts("3", title="Deep learning", year=2016), "9": ItemFacts("9", title="A citing paper")}
    assert online_links("9", REFS[1:2], facts) == []
    facts["3"].year = 2015
    assert [l.b for l in online_links("9", REFS[1:2], facts)] == ["3"]
    facts["3"].year = None
    assert [l.b for l in online_links("9", REFS[1:2], facts)] == ["3"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model")
    store = GraphStore(chroma.fts_path)
    zlib = Mock()
    zlib.get_related_items.return_value = {}
    zlib.get_bibliographic.side_effect = lambda ids: {
        i: {"item_key": f"KEY{i}", "group_id": None, "doi": PAPERS[i][2], "creators": []} for i in ids if i in PAPERS}
    fetch = Mock(side_effect=lambda doi=None, **kw: {"references": [dict(r) for r in REFS[:1]], "cited_by": []} if doi == "10.1/two" else None)
    monkeypatch.setattr(builder_module, "fetch_citation_chain", fetch)
    monkeypatch.setattr(builder_module, "ONLINE_PAUSE", 0)
    return chroma, store, GraphBuilder(chroma, store, zlib), fetch


def index(chroma, store, item_id, refs=""):
    title, year, _, vector = PAPERS[item_id]
    chroma.add_chunks(ids=[f"{item_id}:0"], documents=["Recurrent models such as LSTMs [11] remain strong baselines."],
                      metadatas=[{"item_id": item_id, "item_key": f"KEY{item_id}", "title": title, "year": year, "tags": "",
                                  "collections": "", "chunk_idx": 0, "pdf_path": f"/pdfs/{item_id}.pdf"}],
                      embeddings=[vector])
    store.set_reference_text(item_id, refs)


def test_online_references_round_trip_and_none_means_never_asked(world):
    chroma, store, _, _ = world
    index(chroma, store, "1")
    assert store.online_references("1") is None
    store.set_online_references("1", REFS[:1]); store.set_online_references("2", [])
    assert store.online_references("1") == REFS[:1] and store.online_references("2") == []
    assert store.count_online() == 2
    chroma.delete_item("1")
    assert store.online_references("1") is None


def test_nothing_is_sent_while_the_switch_is_off(world):
    chroma, store, builder, fetch = world
    for i in PAPERS: index(chroma, store, i)
    builder.run()
    fetch.assert_not_called()
    assert builder.status()["steps"]["online"] == {"done": 0, "total": 2}


def test_with_the_switch_on_reference_lists_add_cites_links_and_are_cached(world):
    chroma, store, builder, fetch = world
    for i in PAPERS: index(chroma, store, i)
    builder.online = True
    builder.run()
    assert [(l.a, l.b, l.detail[:27]) for l in store.links_for("2", kinds=["cites"])] == [("2", "1", "Listed by Semantic Scholar:")]
    assert sorted(c.kwargs["doi"] for c in fetch.call_args_list) == ["10.1/two", LSTM_DOI]
    assert store.online_references("1") == [] and builder.status()["steps"]["online"] == {"done": 2, "total": 2}
    builder.run()
    assert fetch.call_count == 2 and len(store.links_for("2", kinds=["cites"])) == 1


def test_a_citation_already_found_in_the_reference_list_is_not_doubled(world):
    chroma, store, builder, _ = world
    index(chroma, store, "1"); index(chroma, store, "2", REFS_TEXT)
    builder.online = True
    builder.run()
    links = store.links_for("2", kinds=["cites"])
    assert len(links) == 1 and not links[0].detail.startswith("Listed by")


def test_a_paper_indexed_later_is_matched_against_lists_already_cached(world):
    chroma, store, builder, fetch = world
    index(chroma, store, "2")
    builder.online = True
    builder.run()
    assert store.links_for("2", kinds=["cites"]) == []
    index(chroma, store, "1")
    builder.online = False
    builder.run()
    assert [(l.a, l.b) for l in store.links_for("1", kinds=["cites"])] == [("2", "1")]
    assert [c.kwargs["doi"] for c in fetch.call_args_list] == ["10.1/two"]


def test_a_rate_limit_stops_the_lookups_and_leaves_them_for_the_next_run(world):
    chroma, store, builder, fetch = world
    for i in PAPERS: index(chroma, store, i)
    fetch.side_effect = requests.HTTPError("429")
    builder.online = True
    builder.run()
    steps = builder.status()["steps"]
    assert fetch.call_count == 1 and builder.status()["error"] is None
    assert steps["online"] == {"done": 0, "total": 2} and steps["similar"] == {"done": 3, "total": 3}


def test_a_paper_added_later_is_not_cited_twice_when_the_pdf_list_names_it(world):
    chroma, store, builder, _ = world
    index(chroma, store, "2", REFS_TEXT)
    builder.online = True
    builder.run()
    index(chroma, store, "1")
    builder.run()
    links = store.links_for("2", kinds=["cites"])
    assert [(l.a, l.b, l.a_chunk) for l in links] == [("2", "1", "2:0")]


def test_switching_the_lookup_off_mid_run_sends_no_more_requests(world):
    chroma, store, builder, fetch = world
    for i in PAPERS: index(chroma, store, i)
    builder.online = True

    def first_answer(doi=None, **kw):
        builder.online = False
        return None
    fetch.side_effect = first_answer
    builder.run()
    assert fetch.call_count == 1


def test_built_papers_are_asked_when_the_switch_is_turned_on_later(world):
    chroma, store, builder, fetch = world
    for i in PAPERS: index(chroma, store, i)
    builder.run()
    order = []
    fetch.side_effect = lambda doi=None, **kw: order.append(("fetch", store.pending("similar", ["1", "2", "3"]))) or None
    builder.online = True
    builder.run()
    assert [n for n, _ in order] == ["fetch", "fetch"] and builder.status()["steps"]["online"] == {"done": 2, "total": 2}
