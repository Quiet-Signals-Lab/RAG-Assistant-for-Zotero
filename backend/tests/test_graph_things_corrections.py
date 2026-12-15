import pytest

from backend.graph.corrections import Corrections
from backend.graph.things import effective_groups, parse_thing_id, thing_id


def ref(key, w, kind="method"):
    return {"item_key": key, "kind": kind, "wording": w}


def memory():
    saved = {}
    return saved, Corrections(load=lambda: saved.get("s", {}), save=lambda s: saved.update(s=s) or True)


def row(kind, **data):
    return {"id": kind, "kind": kind, "at": "", **data}


M = [("K1", "method", "bert fine tuned", 1), ("K2", "method", "fine tuned bert", 1),
     ("K3", "method", "bilstm crf", 2), ("K4", "method", "bilstm crf", 2), ("K5", "method", "lstm", 3)]
BERT = "method:K1:bert fine tuned"


def test_mention_corrections_are_validated_and_kept():
    _, c = memory()
    same = c.add("same", {"a": [ref("K1", "bert")], "b": [ref("K2", "fine tuned bert")], "a_label": "BERT (Lee 2020)", "x": 1})
    assert same["a"] == [ref("K1", "bert")] and same["a_label"] == "BERT (Lee 2020)" and "x" not in same
    assert c.add("rename", {"mention": ref("K1", "bert"), "name": "  BERT fine-tuning "})["name"] == "BERT fine-tuning"
    c.add("not_this", {"mention": ref("K1", "bert")})
    c.add("kind_of", {"a": [ref("K1", "bert")], "b": [ref("K3", "transformers")]})
    c.add("different", {"a": [ref("K1", "bert")], "b": [ref("K2", "fine tuned bert")]})
    assert [r["kind"] for r in c.all()] == ["different", "kind_of", "not_this", "rename", "same"]


@pytest.mark.parametrize("kind, data", [
    ("same", {"a": [], "b": [ref("K2", "x")]}),
    ("same", {"a": [ref("K1", "x")], "b": [ref("K2", "x", kind="dataset")]}),
    ("different", {"a": [ref("", "x")], "b": [ref("K2", "x")]}),
    ("kind_of", {"a": [ref("K1", "x", kind="planet")], "b": [ref("K2", "y", kind="planet")]}),
    ("rename", {"mention": ref("K1", "x"), "name": "   "}),
    ("not_this", {"mention": {"item_key": "K1"}}),
    ("not_connected", {"a_key": "A", "b_key": "B", "link": "method", "a_wording": "bert"}),
])
def test_a_malformed_mention_correction_is_refused(kind, data):
    with pytest.raises(ValueError):
        memory()[1].add(kind, data)


def test_not_connected_for_one_shared_thing_names_its_two_mentions():
    _, c = memory()
    c.add("not_connected", {"a_key": "B", "b_key": "A", "link": "method", "a_wording": "bert", "b_wording": "fine tuned bert"})
    c.add("not_connected", {"a_key": "A", "b_key": "C", "link": "similar"})
    assert c.hidden() == {("A", "C", "similar")}
    assert c.hidden_mentions() == {("A", "B", "method", "fine tuned bert", "bert")}


def test_unknown_kinds_and_malformed_rows_survive_and_do_not_break_reads():
    odd = {"id": "x", "kind": "future", "at": ""}
    saved = {"s": {"corrections": [odd, "junk", {"kind": "same"}, row("not_connected", a_key="A", b_wording="w")]}}
    c = Corrections(load=lambda: saved["s"], save=lambda s: saved.update(s=s) or True)
    assert c.hidden() == set() and c.hidden_mentions() == set()
    c.add("not_this", {"mention": ref("K1", "bert")})
    assert odd in saved["s"]["corrections"] and c.undo("nope") is False
    assert effective_groups(M, [{"kind": "same"}, {"kind": "not_this", "mention": 3}, odd]) == effective_groups(M, [])


def test_thing_ids_name_a_mention():
    assert thing_id(("K1", "method", "bert fine tuned")) == BERT
    assert parse_thing_id(BERT) == ("K1", "method", "bert fine tuned") and parse_thing_id("nonsense") is None
    assert parse_thing_id("method:K1:a: b") == ("K1", "method", "a: b")


def test_the_models_groups_are_named_by_their_first_member():
    g = effective_groups(M, [])
    assert g[("K2", "method", "fine tuned bert")] == BERT and g[("K4", "method", "bilstm crf")] == "method:K3:bilstm crf"


def test_same_merges_two_things():
    g = effective_groups(M, [row("same", a=[ref("K3", "bilstm crf")], b=[ref("K5", "lstm")])])
    assert g[("K5", "method", "lstm")] == g[("K4", "method", "bilstm crf")] == "method:K3:bilstm crf"


def test_different_splits_the_first_side_off():
    g = effective_groups(M, [row("different", a=[ref("K2", "fine tuned bert")], b=[ref("K1", "bert fine tuned")])])
    assert g[("K2", "method", "fine tuned bert")] == "method:K2:fine tuned bert" and g[("K1", "method", "bert fine tuned")] == BERT


def test_not_this_removes_the_mention():
    g = effective_groups(M, [row("not_this", mention=ref("K1", "bert fine tuned"))])
    assert ("K1", "method", "bert fine tuned") not in g and g[("K2", "method", "fine tuned bert")] == "method:K2:fine tuned bert"


def test_the_later_correction_wins():
    apart = row("different", a=[ref("K2", "fine tuned bert")], b=[ref("K1", "bert fine tuned")])
    together = row("same", a=[ref("K2", "fine tuned bert")], b=[ref("K1", "bert fine tuned")])
    assert effective_groups(M, [apart, together])[("K2", "method", "fine tuned bert")] == BERT
    assert effective_groups(M, [together, apart])[("K2", "method", "fine tuned bert")] == "method:K2:fine tuned bert"


def test_a_correction_naming_a_mention_that_is_gone_is_skipped():
    gone = row("same", a=[ref("K9", "removed paper")], b=[ref("K5", "lstm")])
    assert effective_groups(M, [gone, row("not_this", mention=ref("K9", "x"))]) == effective_groups(M, [])
