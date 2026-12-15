from backend.graph.attributes import attribute_links, author_name, shared_attributes
from backend.graph.store import ItemFacts


def F(item_id, **kw):
    return ItemFacts(item_id, item_key=f"K{item_id}", **kw)


def test_attribute_links_name_what_two_papers_share():
    a = F("1", tags=["nlp", "bert"], collections=["Thesis"], authors=[("Da San Martino", "G"), ("Nakov", "P")], related=["2"])
    b = F("2", tags=["bert"], collections=["Other"], authors=[("nakov", "P"), ("Yu", "S")], related=["1"])
    links = attribute_links(a, b)
    assert sorted((l.kind, l.detail) for l in links) == [("author", "Nakov, P."), ("related", ""), ("tag", "bert")]
    assert all((l.a, l.b) == ("1", "2") for l in links)
    assert attribute_links(a, b, skip={("tag", "bert")}) != links


def test_same_surname_with_another_initial_is_another_author():
    assert attribute_links(F("1", authors=[("Wang", "L")]), F("2", authors=[("Wang", "Y")])) == []


def test_author_name_without_an_initial():
    assert author_name(("UNESCO", "")) == "UNESCO"


def test_shared_attributes_lists_what_two_or_more_papers_have():
    facts = {
        "1": F("1", tags=["bert"], authors=[("Nakov", "P")]),
        "2": F("2", tags=["bert"]),
        "3": F("3", tags=["solo"], authors=[("Nakov", "P")]),
    }
    assert shared_attributes(facts) == [
        {"kind": "author", "name": "Nakov, P.", "item_ids": ["1", "3"]},
        {"kind": "tag", "name": "bert", "item_ids": ["1", "2"]},
    ]
