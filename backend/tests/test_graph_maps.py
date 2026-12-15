from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.graph.maps import Maps, clean_map, clean_settings

MAP = {"name": "  Propaganda   reading ", "item_ids": ["12", "7", "12"], "seeds": ["12", "99"],
       "settings": {"kinds": ["cites"], "year_from": 2015, "year_to": "x", "collection": "Thesis", "junk": 1},
       "colour_tags": [{"kind": "tag", "name": "bert", "colour": 0}, {"kind": "tag", "name": "nlp", "colour": 0},
                       {"kind": "tag", "name": "x", "colour": 9}],
       "layout": "year",
       "positions": {"12": {"x": 10.26, "y": -4}, "7": {"x": 1, "y": float("nan")}, "99": {"x": 0, "y": 0}, "x": [1, 2]},
       "junk": True}


def memory():
    saved = {"state": {"version": 1, "corrections": [{"id": "c1"}], "maps": []}}
    return saved, Maps(load=lambda: saved["state"], save=lambda s: saved.update(state=s) or True)


def test_clean_map_keeps_only_what_a_map_holds():
    assert clean_map(MAP) == {
        "name": "Propaganda reading", "item_ids": ["12", "7"], "seeds": ["12"],
        "settings": {"kinds": ["cites"], "year_from": 2015, "year_to": None, "collection": "Thesis"},
        "colour_tags": [{"kind": "tag", "name": "bert", "colour": 0}], "layout": "year",
        "positions": {"12": {"x": 10.3, "y": -4.0}}}


def test_clean_settings_fills_the_four_fields():
    assert clean_settings(None) == {"kinds": [], "year_from": None, "year_to": None, "collection": None}
    assert clean_settings({"kinds": ["cites", 3, ""], "year_from": True, "year_to": 2020, "collection": ""}) == \
        {"kinds": ["cites"], "year_from": None, "year_to": 2020, "collection": None}


@pytest.mark.parametrize("change", [{"name": " "}, {"item_ids": []}, {"item_ids": [str(n) for n in range(61)]},
                                    {"item_ids": "12"}, {"layout": "spiral"}])
def test_a_map_without_a_name_papers_or_a_known_arrangement_is_refused(change):
    with pytest.raises(ValueError):
        clean_map({**MAP, **change})


def test_maps_are_saved_replaced_listed_newest_first_and_deleted():
    saved, maps = memory()
    first = maps.put("map-1", MAP)
    second = maps.put("map-2", {**MAP, "name": "Second"})
    assert first["id"] == "map-1" and first["name"] == "Propaganda reading" and first["at"] <= second["at"]
    assert [m["id"] for m in maps.all()] == ["map-2", "map-1"]
    maps.put("map-1", {**MAP, "name": "Renamed"})
    assert [(m["id"], m["name"]) for m in maps.all()] == [("map-1", "Renamed"), ("map-2", "Second")]
    assert saved["state"]["corrections"] == [{"id": "c1"}] and saved["state"]["version"] == 1
    assert maps.delete("map-2") is True and maps.delete("map-2") is False
    assert [m["id"] for m in maps.all()] == ["map-1"]


def test_a_bad_id_or_a_hundred_and_first_map_is_refused():
    _, maps = memory()
    with pytest.raises(ValueError):
        maps.put("../x", MAP)
    for n in range(100):
        maps.put(f"m{n}", MAP)
    with pytest.raises(ValueError):
        maps.put("one-more", MAP)
    assert maps.put("m5", {**MAP, "name": "Still replaceable"})["name"] == "Still replaceable"


@pytest.fixture
def client(monkeypatch):
    bot = Mock()
    monkeypatch.setattr(main, "chatbot", bot)
    return TestClient(main.app), bot


def test_a_saved_map_is_listed_without_the_papers_that_left_the_index(client):
    c, bot = client
    bot.graph.maps.all.return_value = [{"id": "m1", "name": "A", "item_ids": ["1", "2", "3"], "seeds": ["1", "3"]}]
    bot.graph_store.facts.return_value = {"1": object(), "2": object()}
    assert c.get("/api/graph/maps").json() == {
        "maps": [{"id": "m1", "name": "A", "item_ids": ["1", "2"], "seeds": ["1"], "missing": 1}]}


def test_put_and_delete_pass_through_and_report_refusals(client):
    c, bot = client
    bot.graph.maps.put.return_value = {"id": "m1", "name": "A"}
    assert c.put("/api/graph/maps/m1", json={"name": "A"}).json() == {"id": "m1", "name": "A"}
    bot.graph.maps.put.assert_called_once_with("m1", {"name": "A"})
    bot.graph.maps.put.side_effect = ValueError("Give the map a name.")
    refused = c.put("/api/graph/maps/m1", json={})
    assert refused.status_code == 400 and refused.json()["detail"] == "Give the map a name."
    bot.graph.maps.delete.side_effect = lambda map_id: map_id == "m1"
    assert c.delete("/api/graph/maps/m1").json() == {"deleted": True}
    assert c.delete("/api/graph/maps/nope").status_code == 404


def test_a_failed_save_is_an_error_not_a_silent_success():
    maps = Maps(load=lambda: {}, save=lambda state: False)
    with pytest.raises(OSError):
        maps.put("m1", MAP)
    saved, maps = memory()
    maps.put("m1", MAP)
    broken = Maps(load=lambda: saved["state"], save=lambda state: False)
    with pytest.raises(OSError):
        broken.delete("m1")


def test_no_saved_map_refers_to_a_passage():
    _, maps = memory()
    row = maps.put("m1", {**MAP, "item_ids": ["12", "12_3", "7"], "seeds": ["12_3", "12"],
                          "positions": {"12_3": {"x": 1, "y": 1}, "7": {"x": 2, "y": 2}}})
    assert set(row) == {"id", "at", "name", "item_ids", "seeds", "settings", "colour_tags", "layout", "positions"}
    assert row["item_ids"] == ["12", "7"] and row["seeds"] == ["12"] and list(row["positions"]) == ["7"]
    assert all(i.isdigit() for i in row["item_ids"] + row["seeds"] + list(row["positions"]))


def test_an_overlong_id_and_an_out_of_range_position_are_dropped():
    row = clean_map({**MAP, "item_ids": ["1" * 21, "1" * 20, "7"], "seeds": ["7"],
                     "positions": {"7": {"x": 10 ** 400, "y": 1}}})
    assert row["item_ids"] == ["1" * 20, "7"] and row["positions"] == {}


def test_corrections_and_maps_keep_each_other_and_share_one_lock():
    from backend.graph.corrections import Corrections
    import threading
    state = {"version": 1, "corrections": [], "maps": []}
    lock = threading.Lock()
    save = lambda s: state.update(s) or True
    maps, corrections = Maps(lambda: state, save, lock), Corrections(lambda: state, save, lock)
    maps.put("m1", MAP)
    row = corrections.add("not_connected", {"a_key": "A", "b_key": "B", "link": "cites"})
    assert [m["id"] for m in maps.all()] == ["m1"]
    assert corrections.undo(row["id"]) is True
    assert [m["id"] for m in maps.all()] == ["m1"] and maps._lock is corrections._lock


def test_a_hand_edited_row_does_not_fail_the_list(client):
    c, bot = client
    bot.graph.maps.all.return_value = ["junk", {"id": "x"}, {"id": "m1", "item_ids": ["1"], "seeds": 5}]
    bot.graph_store.facts.return_value = {"1": object()}
    assert c.get("/api/graph/maps").json() == {"maps": [{"id": "m1", "item_ids": ["1"], "seeds": [], "missing": 0}]}


def test_switching_the_search_index_keeps_the_saved_maps(tmp_path):
    from backend.interface import ZoteroChatbot
    from backend.vector_db import ChromaClient
    bot = ZoteroChatbot.__new__(ZoteroChatbot)
    bot.zlib, bot.provider_manager = Mock(), Mock()
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="one")
    bot.wire_graph()
    maps = bot.graph.maps = Mock()
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="two")
    bot.wire_graph()
    assert bot.graph.maps is maps


def test_a_map_that_cannot_be_saved_is_an_error(client):
    c, bot = client
    bot.graph.maps.put.side_effect = OSError("Could not save the map.")
    assert c.put("/api/graph/maps/m1", json={"name": "A"}).status_code == 500
