from unittest.mock import Mock

import jsonschema
import pytest
from fastapi.testclient import TestClient

import backend.main as main
from backend.clerk import Clerk, GuardFailure, Result
from backend.graph.map_request import MAP_REQUEST, map_request_input, message

KINDS = [{"id": "cites", "label": "Cites, cited by"}, {"id": "similar", "label": "Similar passages"},
         {"id": "tag", "label": "Your tags"}, {"id": "method", "label": "Same method"}]
COLLECTIONS = ["Thesis", "Reading group", "Propaganda detection"]
NOW = {"kinds": ["cites", "similar"], "year_from": None, "year_to": None, "collection": None}


def read(text, **out):
    """The guarded settings for a model reply to `text`."""
    d = map_request_input(text, KINDS, COLLECTIONS, dict(NOW))
    reply = {"kinds": [], "year_from": None, "year_to": None, "collection": None, **out}
    jsonschema.validate(reply, MAP_REQUEST.schema_for(d))
    return MAP_REQUEST.guard(reply, d)


def test_reads_kinds_years_and_a_collection_the_request_names():
    assert read("only method links after 2018", kinds=["method"], year_from=2019) == {**NOW, "kinds": ["method"], "year_from": 2019}
    assert read("citations in my thesis collection up to 2015", kinds=["cites"], year_to=2015, collection="Thesis") == \
        {"kinds": ["cites"], "year_from": None, "year_to": 2015, "collection": "Thesis"}


def test_input_shortlists_collections_and_tidies_the_text():
    d = map_request_input("  papers from the  reading group ", KINDS, COLLECTIONS, dict(NOW))
    assert d["text"] == "papers from the reading group" and d["collections"] == ["Reading group"]
    assert MAP_REQUEST.fallback(d) == NOW


def test_values_the_request_does_not_state_are_left_as_they_are():
    assert read("after 2018", kinds=["cites"], year_from=2019) == {**NOW, "year_from": 2019}
    assert read("only similar passages", kinds=["similar"], year_from=2015, year_to=2020) == {**NOW, "kinds": ["similar"]}
    assert read("tagged links", kinds=["tag"]) == {**NOW, "kinds": ["tag"]}
    assert read("show everything") == NOW


def test_a_collection_that_is_not_on_the_map_cannot_be_chosen():
    d = map_request_input("papers in my archive collection", KINDS, COLLECTIONS, dict(NOW))
    assert d["collections"] == []
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"kinds": [], "year_from": None, "year_to": None, "collection": "Archive"}, MAP_REQUEST.schema_for(d))


def test_the_word_collection_in_a_collection_filter_does_not_back_the_collections_link_kind():
    kinds = KINDS + [{"id": "collection", "label": "Your collections"}]
    d = map_request_input("only papers in my Thesis collection", kinds, COLLECTIONS, dict(NOW))
    reply = {"kinds": ["collection"], "year_from": None, "year_to": None, "collection": "Thesis"}
    jsonschema.validate(reply, MAP_REQUEST.schema_for(d))
    assert MAP_REQUEST.guard(reply, d) == {**NOW, "collection": "Thesis"}
    # asked for as a kind of link, with no collection chosen, it still counts
    d = map_request_input("only links from your collections", kinds, COLLECTIONS, dict(NOW))
    assert MAP_REQUEST.guard({**reply, "collection": None}, d) == {**NOW, "kinds": ["collection"]}


def test_years_the_wrong_way_round_are_refused():
    with pytest.raises(GuardFailure):
        read("from 2020 to 2010", year_from=2020, year_to=2010)


def test_without_a_model_the_settings_are_unchanged_and_the_message_says_so():
    result = Clerk(None).run(MAP_REQUEST, map_request_input("only citations", KINDS, COLLECTIONS, dict(NOW)))
    assert (result.value, result.source, result.reason) == (NOW, "fallback", "no_model")
    assert message(result, False) == "Reading a typed request needs a language model, and none is set up. Nothing was changed. Use the controls above."
    assert message(Result(NOW, "fallback", "timeout"), False) == "The language model could not read that request. Nothing was changed. Use the controls above."
    assert message(Result(NOW, "fallback", "guard: the years are the wrong way round"), False) == \
        "Those years conflict with the current limit or with each other. Nothing was changed. Use the controls above."
    assert message(Result(NOW, "model"), False) == "Nothing in that request matches a setting here, so nothing was changed."
    assert message(Result(NOW, "model"), True) == "Updated the settings from your request."


@pytest.fixture
def client(monkeypatch):
    bot = Mock()
    monkeypatch.setattr(main, "chatbot", bot)
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"deskClerkCloud": False})
    return TestClient(main.app), bot


def test_the_endpoint_runs_the_job_and_reports_what_changed(client):
    c, bot = client
    bot.clerk.run.return_value = Result({**NOW, "year_from": 2019}, "model")
    body = {"text": "after  2018", "kinds": KINDS, "collections": COLLECTIONS, "settings": NOW}
    assert c.post("/api/graph/map_request", json=body).json() == {
        "settings": {**NOW, "year_from": 2019}, "changed": True, "message": "Updated the settings from your request."}
    job, data = bot.clerk.run.call_args.args
    assert job is MAP_REQUEST and data["text"] == "after 2018" and data["settings"] == NOW
    assert bot.clerk.allow_cloud is False


def test_the_endpoint_lets_the_clerk_use_a_cloud_model_only_when_the_reader_allowed_it(client, monkeypatch):
    c, bot = client
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"deskClerkCloud": True})
    bot.clerk.run.return_value = Result(dict(NOW), "model")
    c.post("/api/graph/map_request", json={"text": "after 2018", "kinds": KINDS, "collections": [], "settings": NOW})
    assert bot.clerk.allow_cloud is True


def test_the_endpoint_without_a_model_changes_nothing(client):
    c, bot = client
    bot.clerk.run.return_value = Result(dict(NOW), "fallback", "no_model")
    out = c.post("/api/graph/map_request", json={"text": "only citations", "kinds": KINDS, "collections": [], "settings": NOW}).json()
    assert out["settings"] == NOW and out["changed"] is False
    assert out["message"].startswith("Reading a typed request needs a language model")


def test_the_endpoint_needs_a_short_request_and_the_current_settings(client):
    c, _ = client
    assert c.post("/api/graph/map_request", json={"text": " ", "settings": NOW}).status_code == 400
    assert c.post("/api/graph/map_request", json={"text": "x" * 501, "settings": NOW}).status_code == 400


def test_the_endpoint_holds_the_model_gate_so_the_graph_builder_waits(client, monkeypatch):
    from backend import clerk
    gate = clerk.ModelGate(quiet=0.0)
    monkeypatch.setattr(clerk, "FOREGROUND", gate)
    c, bot = client
    busy = []
    bot.clerk.run.side_effect = lambda *a: busy.append(gate.busy()) or Result(dict(NOW), "model")
    c.post("/api/graph/map_request", json={"text": "after 2018", "kinds": KINDS, "collections": [], "settings": NOW})
    assert busy == [True] and not gate.busy()
