import sqlite3
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.clerk import Clerk, ModelGate, Result
from backend.graph.aspects import ModelUnavailable
from backend.graph.builder import GraphBuilder, Paused
from backend.graph.jobs import PASSAGE_ASPECT, passage_aspect_input
from backend.graph.store import GraphStore
from backend.vector_db import ChromaClient

REFS = "[11] S. Hochreiter and J. Schmidhuber. Long short-term memory. Neural computation, 9(8):1735-1780, 1997."
PAPERS = {
    "1": ("KEY1", "Long Short-Term Memory", 1997, [("a", [1, 0, 0, 0]), ("b", [0.9, 0.1, 0, 0])]),
    "2": ("KEY2", "A study of recurrent baselines for tagging", 2020,
          [("Recurrent models such as LSTMs [11] remain strong baselines.", [1, 0, 0, 0]), ("c", [0, 0, 1, 0])]),
    "3": ("KEY3", "An unrelated paper about something else", 2021, [("d", [0, 0, 0, 1])]),
    "4": ("KEY4", "Attention mechanisms", 2017, [("e", [0, 1, 0, 0])]),
    "5": ("KEY5", "Untitled", 2019, [("f", [0, 1, 1, 0])]),
}
BIB = {
    "1": {"item_key": "KEY1", "group_id": None, "doi": "", "creators": [{"first": "Sepp", "last": "Hochreiter", "role": "author"}]},
    "2": {"item_key": "KEY2", "group_id": None, "doi": "", "creators": [{"first": "Ann", "last": "Lee", "role": "author"},
                                                                         {"first": "Ed", "last": "Itor", "role": "editor"}]},
    "3": {"item_key": "KEY3", "group_id": 555, "doi": "10.1/three", "creators": []},
    "4": {"item_key": "KEY4", "group_id": None, "doi": "", "creators": [{"first": "Ashish", "last": "Vaswani", "role": "author"}]},
    "5": {"item_key": "KEY5", "group_id": None, "doi": "10.5555/xyz", "creators": []},
}


def index(chroma, store, item_id, refs="", pdf_path=None):
    key, title, year, passages = PAPERS[item_id]
    chroma.add_chunks(
        ids=[f"{item_id}:{i}" for i in range(len(passages))],
        documents=[text for text, _ in passages],
        metadatas=[{"item_id": item_id, "item_key": key, "title": title, "year": year, "tags": "nlp,to-read",
                    "collections": "", "chunk_idx": i, "pdf_path": pdf_path or f"/pdfs/{item_id}.pdf"} for i in range(len(passages))],
        embeddings=[vector for _, vector in passages],
    )
    store.set_reference_text(item_id, refs)


@pytest.fixture
def world(tmp_path):
    chroma = ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model")
    store = GraphStore(chroma.fts_path)
    zlib = Mock()
    zlib.get_related_items.return_value = {"1": ["3"], "3": ["1"]}
    zlib.get_bibliographic.side_effect = lambda ids: {i: dict(BIB[i]) for i in ids if i in BIB}
    return chroma, store, zlib, GraphBuilder(chroma, store, zlib)


def test_run_writes_facts_citations_and_similar_links(world):
    chroma, store, _, builder = world
    index(chroma, store, "1"); index(chroma, store, "2", REFS); index(chroma, store, "3")
    builder.run()
    two = store.facts(["2"])["2"]
    assert (two.item_key, two.year, two.tags, two.authors) == ("KEY2", 2020, ["nlp", "to-read"], [("Lee", "A")])
    assert store.facts(["3"])["3"].group_id == 555 and store.facts(["1"])["1"].related == ["3"]
    assert [(l.a, l.b, l.a_chunk) for l in store.links_for("2", kinds=["cites"])] == [("2", "1", "2:0")]
    assert ("1:0", "2:0") in {(l.a_chunk, l.b_chunk) for l in store.links_for("1", kinds=["similar"]) if l.a == "1"}
    assert store.links_for("3") == []
    assert builder.status() == {"running": False, "error": None, "steps": {
        "references": {"done": 3, "total": 3}, "citations": {"done": 3, "total": 3}, "similar": {"done": 3, "total": 3},
        "online": {"done": 0, "total": 1}}, "started": []}


def test_a_paper_added_later_is_found_in_reference_lists_already_built(world):
    chroma, store, _, builder = world
    index(chroma, store, "2", REFS); index(chroma, store, "3")
    builder.run()
    assert store.links_for("2", kinds=["cites"]) == []
    index(chroma, store, "1")
    builder.run()
    assert [(l.a, l.b) for l in store.links_for("1", kinds=["cites"])] == [("2", "1")]


def test_a_reindexed_paper_gets_its_incoming_citation_back(world):
    chroma, store, _, builder = world
    index(chroma, store, "1"); index(chroma, store, "2", REFS)
    builder.run()
    chroma.delete_item("1")  # what _index_one(replace=True) does
    assert store.links_for("2", kinds=["cites"]) == []
    index(chroma, store, "1")
    builder.run()
    assert [(l.a, l.b, l.a_chunk) for l in store.links_for("1", kinds=["cites"])] == [("2", "1", "2:0")]


def test_a_locked_zotero_database_does_not_stop_the_build(world):
    chroma, store, zlib, builder = world
    zlib.get_bibliographic.side_effect = sqlite3.OperationalError("database is locked")
    zlib.get_related_items.side_effect = sqlite3.OperationalError("database is locked")
    index(chroma, store, "1"); index(chroma, store, "2", REFS)
    builder.run()
    assert builder.status()["error"] is None
    assert store.facts(["1"])["1"].title == "Long Short-Term Memory" and store.facts(["1"])["1"].authors == []
    assert store.facts(["1"])["1"].item_key == "KEY1"
    assert [(l.a, l.b) for l in store.links_for("2", kinds=["cites"])] == [("2", "1")]


def test_a_missing_pdf_leaves_that_paper_pending_and_builds_the_rest(world):
    chroma, store, _, builder = world
    index(chroma, store, "1"); index(chroma, store, "2", REFS)
    with sqlite3.connect(chroma.fts_path) as conn:
        conn.execute("DELETE FROM graph_refs WHERE item_id = '1'")  # /pdfs/1.pdf does not exist on disk
    builder.run()
    steps = builder.status()["steps"]
    assert steps["references"] == {"done": 1, "total": 2}
    assert steps["citations"] == {"done": 1, "total": 2}
    assert [(l.a, l.b) for l in store.links_for("2", kinds=["cites"])] == [("2", "1")]


def test_building_a_paper_that_is_no_longer_indexed_does_nothing(world):
    _, store, _, builder = world
    builder.build_item("404")
    assert store.count_done("citations") == 0


def test_pause_stops_between_papers(world, monkeypatch):
    chroma, store, _, builder = world
    index(chroma, store, "1"); index(chroma, store, "2", REFS); index(chroma, store, "3")
    real = builder.build_item
    monkeypatch.setattr(builder, "build_item", lambda item_id: (real(item_id), builder.pause())[0])
    builder.run()
    assert builder.status()["steps"]["similar"]["done"] == 1


def test_an_error_in_the_background_thread_is_reported(world, monkeypatch):
    _, _, _, builder = world
    monkeypatch.setattr(builder, "run", Mock(side_effect=RuntimeError("boom")))
    assert builder.start() is True
    builder._thread.join(5)
    assert builder.status()["error"] == "boom" and builder.status()["running"] is False


def test_only_one_background_run_at_a_time(world, monkeypatch):
    import threading
    _, _, _, builder = world
    gate = threading.Event()
    monkeypatch.setattr(builder, "run", lambda: gate.wait(5))
    assert builder.start() is True and builder.status()["running"] is True
    assert builder.start() is False
    gate.set()
    builder._thread.join(5)


def test_a_locked_zotero_database_keeps_the_facts_read_before(world):
    chroma, store, zlib, builder = world
    index(chroma, store, "1"); index(chroma, store, "3")
    builder.run()
    zlib.get_bibliographic.side_effect = sqlite3.OperationalError("database is locked")
    zlib.get_related_items.side_effect = sqlite3.OperationalError("database is locked")
    builder.run()
    one, three = store.facts(["1", "3"]).values()
    assert one.authors == [("Hochreiter", "S")] and one.related == ["3"]
    assert (three.doi, three.group_id, three.item_key) == ("10.1/three", 555, "KEY3")


def test_a_start_during_a_build_makes_it_go_round_again(world):
    chroma, store, _, builder = world
    index(chroma, store, "2", REFS); index(chroma, store, "3")
    real, calls = builder.run, []

    def run():
        calls.append(1)
        real()
        if len(calls) == 1:  # a paper is indexed while the build is running
            index(chroma, store, "1")
            assert builder.start() is False

    builder.run = run
    assert builder.start() is True
    builder.wait(10)
    assert len(calls) == 2 and builder.status()["running"] is False
    assert [(l.a, l.b) for l in store.links_for("1", kinds=["cites"])] == [("2", "1")]


def test_wait_returns_at_once_when_nothing_runs(world):
    world[3].wait(1)


def test_authors_and_dois_read_after_a_locked_run_bring_the_citations_that_need_them(world):
    chroma, store, zlib, builder = world
    refs = "[1] A. Vaswani. Attention mechanisms. Journal, 2017. [2] Someone. Another work. doi:10.5555/xyz"
    index(chroma, store, "2", refs); index(chroma, store, "4"); index(chroma, store, "5")
    real = zlib.get_bibliographic.side_effect
    zlib.get_bibliographic.side_effect = sqlite3.OperationalError("database is locked")
    builder.run()  # the facts come from the index: no authors, no DOI
    assert store.links_for("2", kinds=["cites"]) == []
    zlib.get_bibliographic.side_effect = real
    builder.run()
    assert {(l.a, l.b) for l in store.links_for("2", kinds=["cites"])} == {("2", "4"), ("2", "5")}


def test_each_paper_is_built_right_after_its_reference_text_is_read(world, monkeypatch):
    chroma, store, _, builder = world
    for i in "123":
        index(chroma, store, i)
    with sqlite3.connect(chroma.fts_path) as conn:
        conn.execute("DELETE FROM graph_refs")
    seen = []
    real_backfill, real_build = builder.backfill_references, builder.build_item
    monkeypatch.setattr(builder, "backfill_references", lambda i: seen.append(("read", i)) or real_backfill(i))
    monkeypatch.setattr(builder, "build_item", lambda i: seen.append(("build", i)) or real_build(i))
    builder.run()
    assert seen == [(step, i) for i in "123" for step in ("read", "build")]


def test_similar_links_do_not_wait_for_reference_text(world):
    chroma, store, _, builder = world
    index(chroma, store, "1"); index(chroma, store, "2", REFS)
    with sqlite3.connect(chroma.fts_path) as conn:
        conn.execute("DELETE FROM graph_refs WHERE item_id = '1'")  # /pdfs/1.pdf is missing
    builder.run()
    assert store.reference_text("1") is None
    assert store.pending("similar", ["1", "2"]) == [] and store.pending("citations", ["1", "2"]) == ["1"]
    assert ("1", "2") in {(l.a, l.b) for l in store.links_for("1", kinds=["similar"])}


def test_a_pdf_that_cannot_be_parsed_stores_empty_reference_text_and_is_not_retried(world, tmp_path):
    chroma, store, _, builder = world
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    index(chroma, store, "1", pdf_path=str(broken)); index(chroma, store, "2", REFS)
    with sqlite3.connect(chroma.fts_path) as conn:
        conn.execute("DELETE FROM graph_refs WHERE item_id = '1'")
    builder.run()
    assert store.reference_text("1") == ""
    assert store.pending("citations", ["1", "2"]) == []
    assert builder.status()["steps"]["references"] == {"done": 2, "total": 2}


def test_a_chroma_error_on_one_paper_skips_only_that_paper(world, monkeypatch):
    chroma, store, _, builder = world
    index(chroma, store, "1"); index(chroma, store, "2", REFS)
    with sqlite3.connect(chroma.fts_path) as conn:
        conn.execute("DELETE FROM graph_refs WHERE item_id = '1'")
    real = chroma.get_item_metadata

    def get(item_id):
        if item_id == "1":
            raise RuntimeError("chroma hiccup")
        return real(item_id)

    monkeypatch.setattr(chroma, "get_item_metadata", get)
    builder.run()
    assert builder.status()["error"] is None
    assert [(l.a, l.b) for l in store.links_for("2", kinds=["cites"])] == [("2", "1")]


def test_build_right_after_pause_runs_again(world):
    import threading
    chroma, store, _, builder = world
    index(chroma, store, "1"); index(chroma, store, "2", REFS)
    inside, release, calls = threading.Event(), threading.Event(), []
    real = builder.run

    def run():
        calls.append(1)
        if len(calls) == 1:
            inside.set()
            release.wait(5)
        real()

    builder.run = run
    assert builder.start() is True
    inside.wait(5)
    builder.pause()  # the thread is still finishing when the reader presses Build
    assert builder.start() is False
    release.set()
    builder.wait(10)
    assert len(calls) == 2 and store.count_done("similar") == 2


@pytest.fixture
def models(world):
    chroma, store, zlib, _ = world
    builder = GraphBuilder(chroma, store, zlib, gate=ModelGate(quiet=0.0))
    index(chroma, store, "1"); index(chroma, store, "2", REFS); index(chroma, store, "3")
    builder.run()
    done = []
    builder.model_steps["aspects"] = done.append
    return store, builder, done


def settle(builder):
    for _ in range(100):
        if not builder.status()["running"]:
            return
        time.sleep(0.05)
    raise AssertionError("the build did not finish")


def test_a_model_step_runs_only_once_started_and_covers_every_paper_once(models):
    store, builder, done = models
    builder.run_models()
    assert done == []
    store.set_running_steps(["aspects"])
    builder.run_models()
    builder.run_models()
    assert sorted(done) == ["1", "2", "3"] and store.count_done("aspects") == 3


def test_the_paper_the_reader_has_open_goes_first(models):
    store, builder, done = models
    store.set_running_steps(["aspects"])
    builder.focus("3")
    builder.run_models()
    assert done[0] == "3"


def test_a_paper_whose_similar_passages_are_not_found_yet_waits(models):
    store, builder, done = models
    with sqlite3.connect(store.path) as conn:
        conn.execute("DELETE FROM graph_progress WHERE item_id = '2' AND step = 'similar'")
    store.set_running_steps(["aspects"])
    builder.run_models()
    assert sorted(done) == ["1", "3"]


def test_pause_stops_between_papers_and_is_not_resumed_after_a_restart(models):
    store, builder, done = models
    store.set_running_steps(["aspects"])
    builder.model_steps["aspects"] = lambda item_id: (done.append(item_id), builder.pause())
    builder.run_models()
    assert len(done) == 1 and store.running_steps() == []


def test_a_started_step_carries_on_after_a_restart(models, world):
    chroma, store, zlib, _ = world
    _, builder, done = models
    assert builder.start(steps=["aspects"]) is True
    settle(builder)
    assert store.running_steps() == ["aspects"] and sorted(done) == ["1", "2", "3"]
    with sqlite3.connect(store.path) as conn:
        conn.execute("DELETE FROM graph_progress WHERE step = 'aspects'")  # as if the app quit half way
    again = GraphBuilder(chroma, store, zlib, gate=ModelGate(quiet=0.0))
    again.model_steps["aspects"] = done.append
    assert again.start() is True
    settle(again)
    assert len(done) == 6
    with pytest.raises(ValueError):
        again.start(steps=["mentions"])


def test_a_model_that_stops_answering_stops_the_step_with_a_message(models):
    store, builder, _ = models
    def step(item_id):
        raise ModelUnavailable("provider_error: ConnectionError: refused")
    builder.model_steps["aspects"] = step
    store.set_running_steps(["aspects"])
    builder.run_models()
    assert store.count_done("aspects") == 0 and "stopped answering" in builder.status()["error"]
    assert store.running_steps() == ["aspects"]


def test_no_model_call_starts_while_the_reader_is_searching(models):
    store, builder, _ = models
    gate = builder.gate
    calls = []
    builder.clerk = Mock()
    builder.clerk.available.return_value = True
    builder.clerk.model.return_value = "ollama/qwen3:4b"
    builder.clerk.run.side_effect = lambda job, data: calls.append(gate.busy()) or Result("method", "model")
    builder.model_steps["aspects"] = lambda item_id: builder.ask(PASSAGE_ASPECT, passage_aspect_input("t", ""))
    store.set_running_steps(["aspects"])
    with gate.foreground():
        worker = threading.Thread(target=builder.run_models)
        worker.start()
        time.sleep(0.3)
        assert calls == []
    worker.join(5)
    assert calls == [False, False, False]


def test_a_pause_while_waiting_for_the_reader_makes_no_call(models):
    store, builder, _ = models
    builder.clerk = Mock()
    builder.clerk.available.return_value = True
    builder.model_steps["aspects"] = lambda item_id: builder.ask(PASSAGE_ASPECT, passage_aspect_input("t", ""))
    store.set_running_steps(["aspects"])
    with builder.gate.foreground():
        worker = threading.Thread(target=builder.run_models)
        worker.start()
        builder.pause()
        worker.join(5)
    builder.clerk.run.assert_not_called()
    assert store.count_done("aspects") == 0


def test_status_names_the_model_and_estimates_the_time_left(models):
    store, builder, _ = models
    builder.clerk = Mock()
    builder.clerk.model.return_value = "ollama/qwen3:4b"
    seen = []
    builder.model_steps["aspects"] = lambda item_id: seen.append(builder.status()["steps"]["aspects"])
    store.set_running_steps(["aspects"])
    builder.run_models()
    assert seen[0] == {"done": 0, "total": 3, "model": "ollama/qwen3:4b", "eta_seconds": None}
    assert seen[1]["done"] == 1 and isinstance(seen[1]["eta_seconds"], int)
    status = builder.status()
    assert status["steps"]["aspects"]["eta_seconds"] is None and status["started"] == ["aspects"]


def test_a_cloud_model_needs_the_switch_for_connections(models):
    _, builder, _ = models
    pm = Mock(active_provider_id="openai")
    pm.get_active_model.return_value = "gpt-x"
    pm.get_active_provider.return_value = SimpleNamespace(requires_api_key=True)
    pm.get_credentials.return_value = {"api_key": "sk-test"}
    builder.clerk = Clerk(pm)
    assert builder.model_problem(cloud=False) == (
        "Your language model is a cloud service. Turn on “Use my cloud model for this” to use it here.")
    assert builder.model_problem(cloud=True) == ""
    builder.clerk = Clerk(None)
    assert builder.model_problem(cloud=False) == "No language model is set up. Choose one under Language model."


def test_estimate_sums_what_each_step_would_send_for_its_pending_papers(models):
    _, builder, _ = models
    builder.model_estimates["aspects"] = lambda ids: (5 * len(ids), 5 * len(ids))
    assert builder.estimate(["aspects"]) == {"passages": 15, "calls": 15}
    with pytest.raises(ValueError):
        builder.estimate(["mentions"])


def test_a_stand_in_answer_leaves_the_paper_for_a_later_run(models):
    store, builder, done = models
    builder.model_steps["aspects"] = lambda item_id: done.append(item_id) or item_id != "2"
    store.set_running_steps(["aspects"])
    builder.run_models()
    assert done == ["1", "2", "3"] and store.pending("aspects", ["1", "2", "3"]) == ["2"]
    builder.run_models()
    assert done == ["1", "2", "3", "2"]


def test_indexing_holds_the_build_and_keeps_the_started_steps(models):
    store, builder, done = models
    store.set_running_steps(["aspects"])
    builder.hold()
    builder.run_models()
    assert done == [] and store.running_steps() == ["aspects"]


def test_a_paper_indexed_meanwhile_is_built_before_the_next_model_call(models):
    store, builder, _ = models
    order = []
    real = builder.run
    builder.run = lambda: (order.append("run"), real())
    builder.model_steps["aspects"] = lambda item_id: (order.append(item_id), item_id == "1" and builder.start())
    assert builder.start(steps=["aspects"]) is True
    settle(builder)
    assert order == ["run", "1", "run", "2", "3"]


def test_a_step_started_with_no_model_says_so_and_finishes_no_paper(models, world):
    from backend.graph.aspects import label_item
    chroma, store, _, _ = world
    _, builder, _ = models
    builder.model_steps["aspects"] = lambda item_id: label_item(item_id, store=store, chroma=chroma, ask=builder.ask)
    store.set_running_steps(["aspects"])
    builder.run_models()
    assert builder.status()["error"] == "No language model is set up. Choose one under Language model."
    assert store.count_done("aspects") == 0 and store.running_steps() == ["aspects"]


def test_the_cloud_switch_is_used_only_when_a_start_asks_for_it(models):
    store, builder, _ = models
    builder.start(steps=["aspects"], cloud=True)
    settle(builder)
    assert builder.clerk.allow_cloud is True
    builder.start()
    settle(builder)
    assert builder.clerk.allow_cloud is False
    builder.clerk = Clerk(Mock())
    builder.model_problem(cloud=True)
    assert builder.clerk.allow_cloud is False


def test_wanted_cells_are_filled_without_a_started_step(models):
    store, builder, done = models
    filled = []
    builder.cell_step = lambda item_id, wanted: filled.append((item_id, wanted))
    builder.want_cells({"2": ["method"], "1": ["method", "data"]}, cloud=False)
    for _ in range(100):
        if not builder.cells_working():
            break
        time.sleep(0.05)
    assert filled == [("2", ["method"]), ("1", ["method", "data"])] and done == []


def wait_cells(builder):
    for _ in range(100):
        if not builder.cells_working() and not builder.status()["running"]:
            return
        time.sleep(0.05)
    raise AssertionError("the cells were not filled")


def test_a_hold_while_cells_are_filled_clears_the_queue(models):
    store, builder, done = models
    def held(item_id, wanted):
        builder.hold()
        raise Paused()
    builder.cell_step = held
    builder.want_cells({"1": ["method"], "2": ["data"]}, cloud=False)
    wait_cells(builder)
    assert builder._wanted == {} and not builder.cells_working()


def test_the_model_stopping_clears_the_queue(models):
    store, builder, done = models
    def down(item_id, wanted):
        raise ModelUnavailable("provider_error: ConnectionError: refused")
    builder.cell_step = down
    builder.want_cells({"1": ["method"], "2": ["data"]}, cloud=False)
    wait_cells(builder)
    assert builder._wanted == {} and not builder.cells_working()
    assert "stopped answering" in builder.status()["error"]


def test_cells_queued_twice_for_an_item_join_their_columns(models):
    store, builder, done = models
    builder._running = True  # a run is in progress, so nothing is filled yet
    builder.want_cells({"1": ["method"]}, cloud=False)
    builder.want_cells({"1": ["data", "method"], "2": ["finding"]}, cloud=False)
    assert builder._wanted == {"1": ["method", "data"], "2": ["finding"]} and builder.cells_working()


def test_pause_forgets_the_wanted_cells(models):
    store, builder, done = models
    builder._running = True
    builder.want_cells({"1": ["method"]}, cloud=False)
    builder.pause()
    assert not builder.cells_working()


def test_cells_wanted_during_a_run_are_filled_by_that_run(models):
    store, builder, done = models
    filled, started = [], threading.Event()
    release = threading.Event()

    def slow(item_id, wanted):
        filled.append(item_id)
        started.set()
        release.wait(5)
    builder.cell_step = slow
    builder.want_cells({"1": ["method"]}, cloud=False)
    assert started.wait(5)
    builder.want_cells({"2": ["data"]}, cloud=False)  # the thread is busy: it must be picked up by it
    release.set()
    wait_cells(builder)
    assert filled == ["1", "2"]


def cloud_clerk():
    pm = Mock(active_provider_id="openai")
    pm.get_active_model.return_value = "gpt-x"
    pm.get_active_provider.return_value = SimpleNamespace(requires_api_key=True)
    pm.get_credentials.return_value = {"api_key": "sk-test"}
    clerk = Clerk(pm)
    clerk._ask = Mock(return_value=("method", "method"))
    return clerk


def test_turning_the_cloud_switch_off_stops_a_cloud_run_at_its_next_call(models):
    from backend.graph.builder import CLOUD_OFF
    from backend.graph.aspects import label_item
    store, builder, _ = models
    builder.clerk = cloud_clerk()
    builder.clerk.allow_cloud = True
    done = []

    def step(item_id):
        done.append(builder.ask(PASSAGE_ASPECT, passage_aspect_input(item_id, "")).reason)
        if done[-1] == "no_model":
            raise ModelUnavailable("no_model")
        builder.clerk.allow_cloud = False  # what saving graphCloud off does (main.update_settings)
    builder.model_steps["aspects"] = step
    store.set_running_steps(["aspects"])
    builder.run_models()
    assert done == ["", "no_model"] and builder.clerk._ask.call_count == 1
    assert builder.status()["error"] == CLOUD_OFF and store.count_done("aspects") == 1


def test_a_start_no_request_asked_for_uses_the_standing_cloud_consent(models):
    store, builder, _ = models
    builder.cloud_consent = True
    builder.start()
    settle(builder)
    assert builder.clerk.allow_cloud is True
    builder.start(cloud=False)  # a request that asks for local wins
    settle(builder)
    assert builder.clerk.allow_cloud is False
    builder.cloud_consent = False
    builder.start()
    settle(builder)
    assert builder.clerk.allow_cloud is False


def test_compare_never_changes_the_cloud_setting_of_a_run_under_way(models):
    store, builder, _ = models
    builder.clerk.allow_cloud = True
    builder._running = True
    builder.want_cells({"1": ["method"]}, cloud=False)
    assert builder.clerk.allow_cloud is True


def test_the_readers_pause_holds_against_compare_until_started_again(models):
    store, builder, _ = models
    builder._running = True
    builder.pause()
    builder.want_cells({"1": ["method"]}, cloud=False)
    assert not builder.cells_working() and builder._paused.is_set()
    builder._running = False
    builder.start()
    settle(builder)
    assert builder.paused_by_reader is False
    builder.hold()  # a system hold is not the reader's pause: Compare still releases it
    builder._running = True
    builder.want_cells({"1": ["method"]}, cloud=False)
    assert builder.cells_working() and not builder._paused.is_set()


def test_a_hold_between_papers_clears_the_cells_queue(models):
    store, builder, _ = models

    def step(item_id):
        with builder._lock:
            builder._wanted["1"] = ["method"]
        builder.hold()
    builder.model_steps["aspects"] = step
    store.set_running_steps(["aspects"])
    builder.run_models()
    assert builder._wanted == {}


def test_compare_does_not_queue_again_the_columns_in_hand(models):
    store, builder, _ = models
    builder._running = True
    builder._cell = ("1", ["method", "data"])
    builder.want_cells({"1": ["method", "finding"], "2": ["data"]}, cloud=False)
    builder.want_cells({"1": ["data"]}, cloud=False)
    assert builder._wanted == {"1": ["finding"], "2": ["data"]}


def test_five_timed_out_calls_in_a_row_stop_the_step(models):
    from backend.graph.builder import NOT_ANSWERING
    store, builder, _ = models
    builder.clerk = Mock()
    builder.clerk.available.return_value = True
    answers = iter([Result("none", "fallback", "timeout")] * 4 + [Result("method", "model")]
                   + [Result("none", "fallback", "timeout")] * 9)
    builder.clerk.run.side_effect = lambda job, data: next(answers)
    builder.model_steps["aspects"] = lambda item_id: [builder.ask(PASSAGE_ASPECT, passage_aspect_input(item_id, ""))
                                                      for _ in range(4)] and False
    store.set_running_steps(["aspects"])
    builder.run_models()
    assert builder.clerk.run.call_count == 10  # the model's answer in between starts the count again
    assert builder.status()["error"] == NOT_ANSWERING and store.count_done("aspects") == 0
    assert store.running_steps() == ["aspects"]


def test_compare_with_no_model_fills_cells_from_headings_and_sends_nothing(models, world):
    from backend.graph import aspects
    from backend.graph.aspects import fill_cells
    chroma, store, _, _ = world
    _, builder, _ = models
    builder.clerk = cloud_clerk()  # a cloud model with the switch off: nothing may be sent
    cands = [{"id": "1:0", "text": "a", "section": "Results", "page": 1}, {"id": "1:1", "text": "b", "section": "Method", "page": 2}]
    builder.cell_step = lambda item_id, wanted: fill_cells(item_id, wanted, store=store, candidates=lambda i, p: cands,
                                                           ask=builder.ask, wait=builder.wait_turn)
    out = aspects.compare_rows(["1"], ["method"], store=store, chroma=chroma, model_ready=False)
    builder.want_cells(out["missing"], cloud=False)
    wait_cells(builder)
    builder.clerk._ask.assert_not_called()
    assert store.cells(["1"]) == {"1": {"method": ("1:1", "no_model")}}
    assert aspects.compare_rows(["1"], ["method"], store=store, chroma=chroma, model_ready=False)["missing"] == {}
    assert aspects.compare_rows(["1"], ["method"], store=store, chroma=chroma, model_ready=True)["missing"] == {"1": ["method"]}


def test_the_readers_pause_stops_a_regroup(world):
    _, _, _, builder = world
    stopped = []
    builder.on_pause = lambda: stopped.append(True)
    builder.pause()
    assert stopped == [True]


def test_works_are_found_once_the_citations_are_built_and_again_only_for_a_paper_newly_read(world, monkeypatch):
    chroma, store, _, builder = world
    lists = ("A. Lee and B. Hochreiter. Long short-term memory for sequences. In Proceedings, 1997. "
             "C. Dee and D. Vaswani. Attention mechanisms for tagging tasks. In Proceedings, 2017.")
    index(chroma, store, "1", lists); index(chroma, store, "2", lists); index(chroma, store, "3")
    builder.run()
    assert set(store.facts()) == {"1", "2", "3"}
    assert sorted(t for _, t in store.work_mates("1", 30)) == [
        "Attention mechanisms for tagging tasks", "Long short-term memory for sequences"]
    assert store.pending("works", ["1", "2"]) == [] and store.pending("works", ["3"]) == []
    calls = []
    monkeypatch.setattr(builder, "build_works", lambda: calls.append(1))
    builder.run()
    assert calls == []
    index(chroma, store, "4", lists)
    builder.run()
    assert calls == [1]
