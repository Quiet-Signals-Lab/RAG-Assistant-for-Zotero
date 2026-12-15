import sqlite3
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import backend.main as main

real_load_settings = main.load_settings


@pytest.fixture
def client(monkeypatch, tmp_path):
    bot = Mock()
    bot.is_indexing = False
    bot.graph_builder.paused_by_reader = False
    bot.graph_builder.cloud_consent = False
    bot.graph_builder.model_problem.return_value = ""
    bot.graph_things.regrouping = False
    bot.graph_things.error = ""
    monkeypatch.setattr(main, "chatbot", bot)
    pm = Mock()
    pm.get_active_profile.return_value = {"id": "default", "name": "Default"}
    pm.load_profile_settings.return_value = {}  # later plans' endpoints read settings
    pm.get_profile_graph_answers_file.return_value = tmp_path / "graph_answers.sqlite3"
    monkeypatch.setattr(main, "profile_manager", pm)
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {})  # the build endpoint reads the settings
    return TestClient(main.app), bot


def test_status_build_and_pause(client):
    c, bot = client
    bot.graph_builder.status.return_value = {"running": False, "error": None, "steps": {}}
    bot.graph_builder.start.return_value = True
    assert c.get("/api/graph/status").json() == {"running": False, "error": None, "steps": {}, "model_problem": "",
                                                    "regrouping": False, "regroup_error": ""}
    assert c.post("/api/graph/build").json() == {"started": True}
    assert c.post("/api/graph/pause").json() == {"paused": True}
    bot.graph_builder.pause.assert_called_once_with()


def test_build_waits_for_indexing(client):
    c, bot = client
    bot.is_indexing = True
    response = c.post("/api/graph/build")
    assert response.status_code == 409 and response.json()["detail"] == "Wait for indexing to finish."
    bot.graph_builder.start.assert_not_called()


def test_item_link_and_map_pass_through(client):
    c, bot = client
    bot.graph.for_item.return_value = {"item": {}, "groups": []}
    bot.graph.link.return_value = {"reasons": []}
    bot.graph.map.return_value = {"papers": []}
    assert c.get("/api/graph/item/12").json() == {"item": {}, "groups": []}
    assert c.get("/api/graph/link", params={"a": "1", "b": "2"}).json() == {"reasons": []}
    bot.graph.link.assert_called_once_with("1", "2")
    assert c.post("/api/graph/map", json={"item_ids": ["1", "2"], "kinds": ["cites"], "expand": "2"}).json() == {"papers": []}
    bot.graph.map.assert_called_once_with(["1", "2"], kinds=["cites"], year_from=None, year_to=None,
                                                collection=None, expand="2", limit=60)


def test_a_paper_whose_connections_are_not_built_yet_is_a_404(client):
    c, bot = client
    bot.graph.for_item.side_effect = KeyError("404")
    response = c.get("/api/graph/item/404")
    assert response.status_code == 404 and response.json()["detail"] == "This paper's connections are not ready yet."
    bot.graph.link.side_effect = KeyError("404")
    response = c.get("/api/graph/link", params={"a": "404", "b": "2"})
    assert response.status_code == 404 and response.json()["detail"] == "This paper's connections are not ready yet."


def test_map_needs_a_list_of_item_ids(client):
    c, _ = client
    assert c.post("/api/graph/map", json={"item_ids": "1"}).status_code == 400
    assert c.post("/api/graph/map", json={"item_ids": []}).status_code == 400


def test_a_link_needs_two_different_papers(client):
    c, bot = client
    response = c.get("/api/graph/link", params={"a": "1", "b": "1"})
    assert response.status_code == 400 and response.json()["detail"] == "Choose two different papers."
    bot.graph.link.assert_not_called()


def test_corrections_are_added_listed_and_undone(client):
    c, bot = client
    corrections = bot.graph.corrections
    corrections.add.return_value = {"id": "abc", "kind": "not_connected"}
    corrections.all.return_value = [{"id": "abc"}]
    corrections.undo.side_effect = lambda correction_id: correction_id == "abc"
    body = {"kind": "not_connected", "a_key": "A", "b_key": "B", "link": "similar"}
    assert c.post("/api/graph/corrections", json=body).json() == {"id": "abc", "kind": "not_connected"}
    corrections.add.assert_called_once_with("not_connected", {"a_key": "A", "b_key": "B", "link": "similar"})
    assert c.get("/api/graph/corrections").json() == {"corrections": [{"id": "abc"}]}
    assert c.delete("/api/graph/corrections/abc").json() == {"undone": True}
    assert c.delete("/api/graph/corrections/nope").status_code == 404


def test_a_refused_correction_is_a_400(client):
    c, bot = client
    bot.graph.corrections.add.side_effect = ValueError("Unknown kind of correction: merge")
    assert c.post("/api/graph/corrections", json={"kind": "merge"}).status_code == 400


def test_a_correction_that_cannot_be_saved_is_an_error(client):
    c, bot = client
    bot.graph.corrections.add.side_effect = OSError("Could not save your connections file.")
    bot.graph.corrections.undo.side_effect = OSError("Could not save your connections file.")
    added = c.post("/api/graph/corrections", json={"kind": "not_connected"})
    assert added.status_code == 500 and "Could not save" in added.json()["detail"]
    undone = c.delete("/api/graph/corrections/abc")
    assert undone.status_code == 500 and "Could not save" in undone.json()["detail"]


def test_switching_the_search_index_rewires_the_graph(tmp_path):
    from backend.interface import ZoteroChatbot
    from backend.vector_db import ChromaClient
    bot = ZoteroChatbot.__new__(ZoteroChatbot)
    bot.zlib, bot.provider_manager = Mock(), Mock()
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="one")
    bot.wire_graph()
    corrections = bot.graph.corrections = Mock()
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="two")
    bot.wire_graph()
    assert bot.graph_store.path == bot.chroma.fts_path
    assert bot.graph.corrections is corrections
    from backend.graph.things import DESCRIBE_PER_PAPER, KIND_OF_PER_PAPER, PASSAGES_PER_PAPER, SAME_CHECKS_PER_PAPER
    bot.graph_things.look_for = {"methods": False, "data": True, "sources": True}
    old_things = bot.graph_things
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="three")
    bot.wire_graph()
    assert bot.graph_things is not old_things
    assert bot.graph_builder.model_steps["things"] == bot.graph_things.build_item
    assert bot.graph_builder.on_pause == bot.graph_things.stop
    assert bot.graph.things.store is bot.graph_store and bot.graph_things.look_for == {"methods": False, "data": True, "sources": True}
    assert bot.graph.things.look_for == bot.graph_things.look_for
    assert bot.graph_builder.model_estimates["things"](["1", "2"]) == (
        2 * PASSAGES_PER_PAPER, 2 * (PASSAGES_PER_PAPER + DESCRIBE_PER_PAPER + SAME_CHECKS_PER_PAPER + KIND_OF_PER_PAPER))


def test_a_metadata_sync_refreshes_the_papers_facts(client, monkeypatch):
    c, bot = client
    migration = Mock()
    migration.migrate_all_metadata.return_value = {"unique_items": 3}
    monkeypatch.setattr("backend.metadata_migration.MetadataMigration", lambda chroma, zlib: migration)
    assert c.post("/api/metadata/sync").json()["status"] == "completed"
    bot.graph_builder.start.assert_called_once_with()


def test_a_non_text_key_is_a_400_and_nothing_is_stored(client):
    from backend.graph.corrections import Corrections
    c, bot = client
    saved = {}
    bot.graph.corrections = Corrections(load=lambda: saved.get("state", {}),
                                        save=lambda s: saved.update(state=s) or True)
    response = c.post("/api/graph/corrections", json={"kind": "not_connected", "a_key": 1, "b_key": "B", "link": "similar"})
    assert response.status_code == 400 and saved == {}
    response = c.post("/api/graph/corrections", json={"kind": "not_connected", "a_key": "A", "b_key": "B",
                                                      "link": "similar", "id": "mine"})
    assert response.json()["id"] != "mine"


def test_a_metadata_sync_during_indexing_leaves_the_builder_alone(client, monkeypatch):
    c, bot = client
    bot.is_indexing = True
    migration = Mock()
    migration.migrate_all_metadata.return_value = {"unique_items": 3}
    monkeypatch.setattr("backend.metadata_migration.MetadataMigration", lambda chroma, zlib: migration)
    assert c.post("/api/metadata/sync").json()["status"] == "completed"
    bot.graph_builder.start.assert_not_called()


def test_a_profile_switch_stops_the_old_graph_builder_first(client, monkeypatch):
    c, old = client
    order = []
    old.stop_graph.side_effect = lambda: order.append("stop")
    monkeypatch.setattr(main, "initialize_chatbot", lambda: order.append("init") or Mock())
    main.profile_manager.set_active_profile.return_value = True
    assert c.post("/api/profiles/other/activate").status_code == 200
    assert order == ["stop", "init"]


def test_stop_graph_pauses_and_waits_for_the_builder_and_is_safe_without_one():
    from backend.interface import ZoteroChatbot
    bot = ZoteroChatbot.__new__(ZoteroChatbot)
    bot.stop_graph()
    bot.graph_builder = Mock()
    bot.stop_graph()
    assert [c[0] for c in bot.graph_builder.method_calls] == ["hold", "wait"]


def test_the_online_lookup_is_off_by_default(client, monkeypatch):
    monkeypatch.setattr(main, "load_settings", real_load_settings)  # the fixture stubs it
    main.profile_manager.load_profile_settings.return_value = None
    main.profile_manager.get_profile_chroma_path.return_value = "/tmp/chroma"
    assert main.load_settings("default")["graphOnlineCitations"] is False


def test_saving_the_switch_reaches_the_builder(client, monkeypatch):
    c, bot = client
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"graphOnlineCitations": False, "providers": {}})
    monkeypatch.setattr(main, "save_settings", lambda *a, **k: True)
    assert c.post("/api/settings", json={"graphOnlineCitations": True}).status_code == 200
    assert bot.graph_builder.online is True
    c.post("/api/settings", json={"graphOnlineCitations": False})
    assert bot.graph_builder.online is False


def test_the_switch_is_applied_when_the_app_starts(client, monkeypatch):
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"graphOnlineCitations": True, "providers": {}})
    monkeypatch.setattr(main, "ZoteroChatbot", Mock())
    main.profile_manager.get_active_profile.return_value = {"id": "default"}
    assert main.initialize_chatbot().graph_builder.online is True


def test_the_switch_survives_an_embedding_model_switch(tmp_path):
    from backend.interface import ZoteroChatbot
    from backend.vector_db import ChromaClient
    bot = ZoteroChatbot.__new__(ZoteroChatbot)
    bot.zlib, bot.provider_manager = Mock(), Mock()
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="one")
    bot.wire_graph()
    bot.graph_builder.online = bot.graph_builder.cloud_consent = True
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="two")
    bot.wire_graph()
    assert bot.graph_builder.online is True and bot.graph_builder.cloud_consent is True


def test_pdf_gives_what_is_needed_to_open_a_paper(client):
    c, bot = client
    bot.chroma.get_item_metadata.return_value = {"pdf_path": "/z/storage/AB/paper.pdf"}
    bot.zlib.get_bibliographic.return_value = {"12": {"pdf_key": "ATTACH12", "group_id": 555}}
    assert c.get("/api/graph/pdf/12").json() == {"pdf_key": "ATTACH12", "group_id": 555, "pdf_path": "/z/storage/AB/paper.pdf"}


def test_pdf_path_is_a_string_even_when_the_index_stored_none(client):
    c, bot = client
    bot.chroma.get_item_metadata.return_value = {"pdf_path": None}
    bot.zlib.get_bibliographic.return_value = {}
    assert c.get("/api/graph/pdf/12").json()["pdf_path"] == ""


def test_pdf_answers_while_zotero_is_locked_and_404s_for_an_unknown_paper(client):
    c, bot = client
    bot.chroma.get_item_metadata.return_value = {"pdf_path": "/p.pdf"}
    bot.zlib.get_bibliographic.side_effect = sqlite3.OperationalError("database is locked")
    assert c.get("/api/graph/pdf/12").json() == {"pdf_key": None, "group_id": None, "pdf_path": "/p.pdf"}
    bot.chroma.get_item_metadata.return_value = None
    response = c.get("/api/graph/pdf/404")
    assert response.status_code == 404 and response.json()["detail"] == "That paper is not in the index."


def test_the_graph_has_its_own_clerk_and_keeps_its_answers_when_the_index_changes(tmp_path):
    from backend.clerk import Clerk
    from backend.graph.answers import AnswerCache
    from backend.interface import ZoteroChatbot
    from backend.vector_db import ChromaClient
    bot = ZoteroChatbot.__new__(ZoteroChatbot)
    bot.zlib, bot.provider_manager = Mock(), Mock()
    bot.clerk = Clerk(bot.provider_manager)
    bot.clerk.allow_cloud = True  # deskClerkCloud on for search
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="one")
    bot.wire_graph()
    builder = bot.graph_builder
    assert builder.clerk is not bot.clerk and builder.clerk.provider_manager is bot.provider_manager
    assert builder.clerk.allow_cloud is False
    assert set(builder.model_steps) == set(builder.model_estimates) == {"aspects", "things"}
    assert builder.cell_step is not None
    builder.answers = answers = AnswerCache(str(tmp_path / "graph_answers.sqlite3"))
    builder.hold = Mock()
    builder.wait = Mock()
    bot.chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="two")
    bot.wire_graph()
    builder.hold.assert_called_once_with()  # switching keeps the started steps; only the reader's Pause forgets them
    builder.wait.assert_called_once_with()
    assert bot.graph_builder.answers is answers


def test_the_graph_resumes_with_the_profiles_answers_and_its_own_cloud_switch(client, monkeypatch):
    from backend.graph.answers import AnswerCache
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"graphCloud": True, "deskClerkCloud": False, "providers": {}})
    monkeypatch.setattr(main, "ZoteroChatbot", Mock())
    main.profile_manager.get_active_profile.return_value = {"id": "default"}
    builder = main.initialize_chatbot().graph_builder
    assert isinstance(builder.answers, AnswerCache) and builder.cloud_consent is True
    builder.start.assert_called_once_with(cloud=True)


def test_the_graph_builders_clerk_uses_the_chatbots_provider_from_app_start():
    from unittest.mock import patch
    from backend.interface import ZoteroChatbot
    with patch("backend.interface.ZoteroLibrary"), patch("backend.interface.ChromaClient"), \
            patch("backend.interface.GraphStore"), patch("backend.interface.ConversationStore"), patch("backend.interface.ProviderManager") as pm:
        bot = ZoteroChatbot(db_path="/nowhere/zotero.sqlite", chroma_path="/nowhere")
    assert bot.graph_builder.clerk.provider_manager is bot.provider_manager is pm.return_value


@pytest.fixture
def settings(monkeypatch):
    values = {"graphCloud": False, "deskClerkCloud": False}
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: dict(values))
    return values


def test_graph_cloud_is_off_by_default(monkeypatch):
    pm = Mock()
    pm.get_active_profile.return_value = {"id": "default"}
    pm.load_profile_settings.return_value = {}
    pm.get_profile_chroma_path.return_value = "/nowhere/chroma"
    monkeypatch.setattr(main, "profile_manager", pm)
    assert main.load_settings()["graphCloud"] is False


def test_a_model_step_uses_the_cloud_only_with_the_connections_switch(client, settings):
    c, bot = client
    bot.graph_builder.model_problem.return_value = ""
    bot.graph_builder.start.return_value = True
    settings["deskClerkCloud"] = True
    assert c.post("/api/graph/build", json={"steps": ["aspects"], "cloud": True}).json() == {"started": True}
    bot.graph_builder.start.assert_called_with(steps=["aspects"], cloud=False)
    settings["graphCloud"] = True
    c.post("/api/graph/build", json={"steps": ["aspects"], "cloud": True})
    bot.graph_builder.start.assert_called_with(steps=["aspects"], cloud=True)
    c.post("/api/graph/build", json={"steps": ["aspects"], "cloud": False})
    bot.graph_builder.start.assert_called_with(steps=["aspects"], cloud=False)


def test_a_build_without_steps_uses_the_cloud_only_when_asked_and_allowed(client, settings):
    c, bot = client
    bot.graph_builder.start.return_value = True
    settings["graphCloud"] = True
    assert c.post("/api/graph/build").json() == {"started": True}
    bot.graph_builder.start.assert_called_with(steps=None, cloud=None)  # Update connections: the standing consent
    c.post("/api/graph/build", json={"cloud": False})
    bot.graph_builder.start.assert_called_with(steps=None, cloud=False)
    c.post("/api/graph/build", json={"cloud": True})
    bot.graph_builder.start.assert_called_with(steps=None, cloud=True)
    settings["graphCloud"] = False
    c.post("/api/graph/build", json={"cloud": True})
    bot.graph_builder.start.assert_called_with(steps=None, cloud=False)
    c.post("/api/graph/build", json={"steps": []})
    bot.graph_builder.model_problem.assert_not_called()


def test_a_model_step_that_cannot_run_says_why(client, settings):
    c, bot = client
    bot.graph_builder.model_problem.return_value = "No language model is set up. Choose one under Language model."
    response = c.post("/api/graph/build", json={"steps": ["aspects"]})
    assert response.status_code == 409 and response.json()["detail"].startswith("No language model")
    bot.graph_builder.start.assert_not_called()
    assert c.post("/api/graph/build", json={"steps": "aspects"}).status_code == 400
    bot.graph_builder.model_problem.return_value = ""
    bot.graph_builder.start.side_effect = ValueError("Unknown step: mentions")
    assert c.post("/api/graph/build", json={"steps": ["mentions"]}).status_code == 400


def test_focus_and_estimate(client, settings):
    c, bot = client
    assert c.post("/api/graph/focus", json={"item_id": "12"}).json() == {"focused": True}
    bot.graph_builder.focus.assert_called_once_with("12")
    assert c.post("/api/graph/focus", json={}).status_code == 400
    bot.graph_builder.estimate.return_value = {"passages": 40, "calls": 40}
    assert c.get("/api/graph/estimate", params={"steps": "aspects"}).json() == {"passages": 40, "calls": 40}
    bot.graph_builder.estimate.assert_called_once_with(["aspects"])
    bot.graph_builder.estimate.side_effect = ValueError("Unknown step: x")
    assert c.get("/api/graph/estimate", params={"steps": "x"}).status_code == 400


def test_compare_returns_what_is_known_and_asks_for_the_rest(client, settings, monkeypatch):
    c, bot = client
    rows = {"columns": ["method"], "rows": [], "total": 2, "missing": {"2": ["method"]}}
    seen = {}
    monkeypatch.setattr("backend.graph.aspects.compare_rows", lambda ids, columns, **kw: seen.update(kw, ids=ids) or dict(rows))
    bot.graph_builder.model_problem.return_value = ""
    bot.graph_builder.cells_working.return_value = True
    bot.graph_builder.status.return_value = {"error": None}  # there is no builder.error attribute
    out = c.post("/api/graph/compare", json={"item_ids": ["1", "2"], "columns": ["method"]}).json()
    assert out == {"columns": ["method"], "rows": [], "total": 2, "pending": 1, "working": True, "error": None}
    assert seen["ids"] == ["1", "2"] and seen["model_ready"] is True
    bot.graph_builder.want_cells.assert_called_once_with({"2": ["method"]}, cloud=False)
    assert c.post("/api/graph/compare", json={"item_ids": ["1"], "columns": ["theory"]}).status_code == 400
    assert c.post("/api/graph/compare", json={"item_ids": []}).status_code == 400


def test_compare_checks_its_request_and_indexing_before_asking_for_cells(client, settings):
    c, bot = client
    detail = c.post("/api/graph/compare", json={"item_ids": ["1"], "columns": ["theory"]}).json()["detail"]
    assert detail == "Unknown column: theory"
    for bad in ("1", [1], ["x"], [""], ["1"] * 0, ["1", None]):
        assert c.post("/api/graph/compare", json={"item_ids": bad}).status_code == 400
    assert c.post("/api/graph/compare", json={"item_ids": ["1"], "columns": "method"}).status_code == 400
    bot.is_indexing = True
    response = c.post("/api/graph/compare", json={"item_ids": ["1"]})
    assert response.status_code == 409 and response.json()["detail"] == "Wait for indexing to finish."
    bot.graph_builder.want_cells.assert_not_called()


def test_compare_asks_for_the_cloud_only_when_asked_and_allowed(client, settings, monkeypatch):
    c, bot = client
    monkeypatch.setattr("backend.graph.aspects.compare_rows",
                        lambda ids, columns, **kw: {"columns": columns, "rows": [], "total": 1, "missing": {"1": ["method"]}})
    bot.graph_builder.model_problem.return_value = ""
    bot.graph_builder.status.return_value = {"error": None}
    bot.graph_builder.cells_working.return_value = False
    body = {"item_ids": ["1"], "columns": ["method"]}
    settings["deskClerkCloud"] = True
    c.post("/api/graph/compare", json={**body, "cloud": True})
    bot.graph_builder.want_cells.assert_called_with({"1": ["method"]}, cloud=False)
    settings["graphCloud"] = True
    c.post("/api/graph/compare", json=body)
    bot.graph_builder.want_cells.assert_called_with({"1": ["method"]}, cloud=False)
    c.post("/api/graph/compare", json={**body, "cloud": True})
    bot.graph_builder.want_cells.assert_called_with({"1": ["method"]}, cloud=True)


def test_compare_without_a_model_still_asks_for_cells_which_come_from_headings(client, settings, monkeypatch):
    c, bot = client
    monkeypatch.setattr("backend.graph.aspects.compare_rows",
                        lambda ids, columns, **kw: {"columns": columns, "rows": [], "total": 1, "missing": {"1": ["method"]}})
    bot.graph_builder.model_problem.return_value = "No language model is set up. Choose one under Language model."
    bot.graph_builder.cells_working.return_value = True
    bot.graph_builder.status.return_value = {"error": None}
    out = c.post("/api/graph/compare", json={"item_ids": ["1"], "columns": ["method"]}).json()
    assert out["error"].startswith("No language model") and out["pending"] == 1
    bot.graph_builder.want_cells.assert_called_once_with({"1": ["method"]}, cloud=False)
    assert c.post("/api/graph/compare", json={"item_ids": ["\u0661"]}).status_code == 400  # not an ASCII digit


def test_compare_shows_the_first_60_and_says_how_many_were_asked(client, settings, monkeypatch):
    c, bot = client
    seen = {}
    monkeypatch.setattr("backend.graph.aspects.compare_rows",
                        lambda ids, columns, **kw: seen.update(ids=ids) or {"columns": columns, "rows": [], "total": len(ids), "missing": {}})
    bot.graph_builder.status.return_value = {"error": None}
    bot.graph_builder.cells_working.return_value = False
    out = c.post("/api/graph/compare", json={"item_ids": [str(i) for i in range(1, 76)]}).json()
    assert seen["ids"] == [str(i) for i in range(1, 61)] and out["total"] == 75
    assert c.post("/api/graph/compare", json={"item_ids": ["1", "2"]}).json()["total"] == 2


def test_compare_while_the_reader_has_paused_asks_for_nothing_and_says_so(client, settings, monkeypatch):
    c, bot = client
    monkeypatch.setattr("backend.graph.aspects.compare_rows",
                        lambda ids, columns, **kw: {"columns": columns, "rows": [], "total": 1, "missing": {"1": ["method"]}})
    bot.graph_builder.paused_by_reader = True
    out = c.post("/api/graph/compare", json={"item_ids": ["1"], "columns": ["method"]}).json()
    assert out["error"] == "Connections are paused in Library." and out["working"] is False
    bot.graph_builder.want_cells.assert_not_called()


def test_turning_the_cloud_switch_off_stops_a_cloud_run_and_the_standing_consent(client, monkeypatch):
    c, bot = client
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"graphCloud": False, "providers": {}})
    monkeypatch.setattr(main, "save_settings", lambda *a, **k: True)
    assert c.post("/api/settings", json={"graphCloud": True}).status_code == 200
    assert bot.graph_builder.cloud_consent is True
    bot.graph_builder.clerk.allow_cloud = True  # a cloud run under way
    c.post("/api/settings", json={"graphCloud": False})
    assert bot.graph_builder.cloud_consent is False and bot.graph_builder.clerk.allow_cloud is False


def test_status_says_what_stops_the_model_steps_by_connections_own_switch(client):
    c, bot = client
    bot.graph_builder.status.return_value = {"running": False, "error": None, "steps": {}}
    bot.graph_builder.cloud_consent = True
    bot.graph_builder.model_problem.return_value = ""
    assert c.get("/api/graph/status").json()["model_problem"] == ""
    bot.graph_builder.model_problem.assert_called_with(True)


def test_thing_page_review_and_answers_pass_through(client):
    c, bot = client
    bot.graph.thing.return_value = {"id": "method:K:bert fine tuned"}
    assert c.get("/api/graph/thing/method%3AK%3Abert%20fine%20tuned").json() == {"id": "method:K:bert fine tuned"}
    bot.graph.thing.assert_called_once_with("method:K:bert fine tuned")
    bot.graph.review.return_value = {"count": 0, "items": []}
    assert c.get("/api/graph/review").json() == {"count": 0, "items": []}
    bot.graph.answer_review.return_value = {"id": "c1", "kind": "same"}
    assert c.post("/api/graph/review", json={"id": 7, "answer": "same"}).json() == {"id": "c1", "kind": "same"}
    bot.graph.answer_review.assert_called_once_with(7, "same")


def test_a_thing_or_pair_that_is_gone(client):
    c, bot = client
    bot.graph.thing.side_effect = KeyError("x")
    response = c.get("/api/graph/thing/method%3AK%3Ax")
    assert response.status_code == 404 and response.json()["detail"] == "That method, dataset or source is no longer shared by two of your papers."
    bot.graph.answer_review.side_effect = KeyError(7)
    response = c.post("/api/graph/review", json={"id": 7, "answer": "same"})
    assert response.status_code == 404 and response.json()["detail"] == "That pair has already been answered."
    bot.graph.answer_review.side_effect = ValueError("Answer same, different or kind_of.")
    assert c.post("/api/graph/review", json={"id": 7, "answer": "maybe"}).status_code == 400
    assert c.post("/api/graph/review", json={"id": "x", "answer": "same"}).status_code == 400


def test_regroup_waits_for_a_running_build(client):
    c, bot = client
    bot.graph_builder.status.return_value = {"running": True, "error": None, "steps": {}}
    response = c.post("/api/graph/regroup")
    assert response.status_code == 409 and response.json()["detail"] == "Wait for the connections build to finish."
    assert c.get("/api/graph/status").json()["regrouping"] is False
    bot.graph_builder.status.return_value = {"running": False, "error": None, "steps": {}}
    bot.graph_things.start_regroup.return_value = True
    assert c.post("/api/graph/regroup").json() == {"started": True}


def test_regroup_refuses_while_indexing_paused_or_without_a_model(client, monkeypatch):
    c, bot = client
    bot.graph_builder.status.return_value = {"running": False, "error": None, "steps": {}}
    bot.is_indexing = True
    assert c.post("/api/graph/regroup").status_code == 409
    bot.is_indexing = False
    bot.graph_builder.paused_by_reader = True
    assert c.post("/api/graph/regroup").json()["detail"] == "Connections are paused in Library."
    bot.graph_builder.paused_by_reader = False
    bot.graph_builder.model_problem.return_value = "No language model is set up. Choose one under Language model."
    assert c.post("/api/graph/regroup").json()["detail"].startswith("No language model")
    bot.graph_things.start_regroup.assert_not_called()


def test_regroup_uses_the_cloud_only_when_asked_and_allowed(client, monkeypatch):
    c, bot = client
    bot.graph_builder.status.return_value = {"running": False, "error": None, "steps": {}}
    bot.graph_things.start_regroup.return_value = True
    for allowed, asked, expected in ((True, True, True), (True, False, False), (False, True, False)):
        monkeypatch.setattr(main, "load_settings", lambda *a, allowed=allowed, **k: {"graphCloud": allowed})
        c.post("/api/graph/regroup", json={"cloud": asked})
        assert bot.graph_builder.clerk.allow_cloud is expected
        bot.graph_builder.model_problem.assert_called_with(expected)


def test_status_words_a_regroup_failure_for_the_reader(client):
    c, bot = client
    bot.graph_builder.status.return_value = {"running": False, "error": None, "steps": {}}
    seen = {}
    for raw in ("timeout", "provider_error: Traceback (most recent call last)", "no_model"):
        bot.graph_things.error = raw
        seen[raw] = c.get("/api/graph/status").json()["regroup_error"]
    assert seen["timeout"] == "The model is not answering."
    assert seen["provider_error: Traceback (most recent call last)"] == "Grouping stopped before it finished. Try again."
    assert seen["no_model"] and "Traceback" not in "".join(seen.values())


def test_look_for_defaults_and_a_change_reaches_both_halves(client, monkeypatch):
    c, bot = client
    main.profile_manager.load_profile_settings.return_value = None
    main.profile_manager.get_profile_chroma_path.return_value = "/tmp/chroma"
    assert real_load_settings("default")["graphLookFor"] == {"methods": True, "data": True, "sources": False}
    saved = {}
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"graphLookFor": {"methods": True, "data": True, "sources": False}, "providers": {}})
    monkeypatch.setattr(main, "save_settings", lambda s: saved.update(s) or True)
    assert c.post("/api/settings", json={"graphLookFor": {"sources": True, "nonsense": True}}).status_code == 200
    assert bot.graph_things.look_for == bot.graph.things.look_for == {"methods": True, "data": True, "sources": True}
    assert saved["graphLookFor"] == {"methods": True, "data": True, "sources": True}
    bot.graph_things.forget_progress.assert_called_once_with()
    # turning a group off only hides it
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"graphLookFor": {"methods": True, "data": True, "sources": True}, "providers": {}})
    c.post("/api/settings", json={"graphLookFor": {"methods": False, "data": True, "sources": True}})
    assert bot.graph_things.look_for["methods"] is False
    bot.graph_things.forget_progress.assert_called_once_with()


def test_a_thing_column_is_filled_from_the_things_and_never_asked_of_the_model(client, settings, monkeypatch):
    c, bot = client
    rows = {"columns": ["method"], "total": 1, "missing": {},
            "rows": [{"paper": {"item_id": "1"}, "cells": {"method": {"passage": None, "source": "x"}}}]}
    seen = {}
    monkeypatch.setattr("backend.graph.aspects.compare_rows", lambda ids, columns, **kw: seen.update(columns=columns) or dict(rows))
    cell = {"passage": None, "things": [{"id": "method:K:bert", "name": "BERT"}], "source": "things"}
    bot.graph.thing_cells.return_value = {"1": {"method": cell}}
    bot.graph_builder.cells_working.return_value = False
    bot.graph_builder.status.return_value = {"error": None}
    out = c.post("/api/graph/compare", json={"item_ids": ["1"], "columns": ["method", "thing:method"]}).json()
    assert seen["columns"] == ["method"]
    bot.graph.thing_cells.assert_called_once_with(["1"], ["method"])
    assert out["columns"] == ["method", "thing:method"] and out["rows"][0]["cells"]["thing:method"] == cell
    assert out["pending"] == 0
    bot.graph_builder.want_cells.assert_not_called()
    assert c.post("/api/graph/compare", json={"item_ids": ["1"], "columns": ["thing:theory"]}).status_code == 400


def test_a_second_regroup_request_does_not_touch_the_cloud_setting_of_the_running_one(client, monkeypatch):
    c, bot = client
    bot.graph_builder.status.return_value = {"running": False, "error": None, "steps": {}}
    bot.graph_things.regrouping = True
    bot.graph_builder.clerk.allow_cloud = False
    monkeypatch.setattr(main, "load_settings", lambda *a, **k: {"graphCloud": True})
    assert c.post("/api/graph/regroup", json={"cloud": True}).json() == {"started": False}
    assert bot.graph_builder.clerk.allow_cloud is False
    bot.graph_things.start_regroup.assert_not_called()


def test_the_stop_endpoint_trips_the_regroup_stop(client):
    c, bot = client
    assert c.post("/api/graph/regroup/stop").json() == {"stopped": True}
    bot.graph_things.stop.assert_called_once_with()


def test_stop_graph_stops_and_waits_for_a_regroup(monkeypatch):
    from backend.interface import ZoteroChatbot
    bot = ZoteroChatbot.__new__(ZoteroChatbot)
    bot.graph_things = Mock()
    bot.stop_graph()
    assert [c[0] for c in bot.graph_things.method_calls] == ["stop", "wait"]
