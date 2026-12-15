from types import SimpleNamespace

import pytest

from backend.clerk import Clerk
from backend.graph import jobs
from backend.graph.answers import AnswerCache
from backend.profile_manager import ProfileManager


class Manager:
    """Replies with the queued strings in order, as test_clerk.FakeManager does."""
    active_provider_id = "ollama"

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), 0

    def get_active_model(self):
        return "qwen3:4b"

    def get_active_provider(self):
        return SimpleNamespace(requires_api_key=False)

    def get_credentials(self, pid=None):
        return {}

    def chat(self, messages, **kwargs):
        self.calls += 1
        return SimpleNamespace(content=self.replies.pop(0))


DATA = jobs.passage_aspect_input("We trained a CRF on the tagged corpus.", "Introduction")


def test_answers_are_kept_by_job_model_and_input_across_a_restart(tmp_path):
    cache = AnswerCache(str(tmp_path / "graph_answers.sqlite3"))
    assert cache.get("passage_aspect", "ollama/qwen3:4b", DATA) is None
    cache.put("passage_aspect", "ollama/qwen3:4b", DATA, "method")
    assert cache.get("passage_aspect", "ollama/qwen3:4b", dict(reversed(list(DATA.items())))) == "method"
    assert cache.get("passage_aspect", "ollama/llama3.2:3b", DATA) is None
    assert cache.get("pick_aspect_passage", "ollama/qwen3:4b", DATA) is None
    assert AnswerCache(cache.path).get("passage_aspect", "ollama/qwen3:4b", DATA) == "method"
    cache.put("pick_aspect_passage", "m", {"aspect": "data", "passages": []}, 0)
    assert cache.get("pick_aspect_passage", "m", {"aspect": "data", "passages": []}) == 0


def test_a_damaged_file_is_moved_aside_and_the_cache_starts_empty(tmp_path):
    path = tmp_path / "graph_answers.sqlite3"
    path.write_bytes(b"not a database " * 100)
    cache = AnswerCache(str(path))
    cache.put("job", "model", {}, 1)
    assert cache.get("job", "model", {}) == 1
    assert (tmp_path / "graph_answers.sqlite3.bad").read_bytes().startswith(b"not a database")


def test_a_cache_that_cannot_be_opened_never_raises(tmp_path):
    cache = AnswerCache(str(tmp_path / "missing_folder" / "a.sqlite3"))
    cache.put("job", "model", {}, 1)
    assert cache.get("job", "model", {}) is None


def test_the_profile_keeps_the_answers_beside_desk_json(monkeypatch, tmp_path):
    monkeypatch.setattr(ProfileManager, "BASE_DIR", tmp_path)
    monkeypatch.setattr(ProfileManager, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(ProfileManager, "ACTIVE_PROFILE_FILE", tmp_path / "active_profile.json")
    pm = ProfileManager()
    assert pm.get_profile_graph_answers_file("default") == pm.get_profile_dir("default") / "graph_answers.sqlite3"


def test_ask_uses_a_kept_answer_before_the_model_and_keeps_new_model_answers(tmp_path):
    cache = AnswerCache(str(tmp_path / "a.sqlite3"))
    mgr = Manager('{"aspect": "method"}')
    waits = []
    first = jobs.ask(Clerk(mgr), cache, jobs.PASSAGE_ASPECT, DATA, wait=lambda: waits.append(1))
    assert (first.value, first.source) == ("method", "model") and mgr.calls == 1 and waits == [1]
    again = jobs.ask(Clerk(mgr), cache, jobs.PASSAGE_ASPECT, DATA, wait=lambda: waits.append(1))  # a new clerk: its memory is empty
    assert (again.value, again.source, again.reason) == ("method", "model", "kept") and mgr.calls == 1 and waits == [1]


def test_ask_keeps_no_fallback_and_does_not_wait_without_a_model(tmp_path):
    cache = AnswerCache(str(tmp_path / "a.sqlite3"))
    mgr = Manager('{"aspect": "results"}', '{"aspect": "results"}')
    out = jobs.ask(Clerk(mgr), cache, jobs.PASSAGE_ASPECT, DATA)
    assert (out.value, out.source, out.reason) == ("problem", "fallback", "malformed")
    assert cache.get("passage_aspect", "ollama/qwen3:4b", DATA) is None
    waits = []
    assert jobs.ask(Clerk(None), cache, jobs.PASSAGE_ASPECT, DATA, wait=lambda: waits.append(1)).reason == "no_model"
    assert waits == [] and jobs.ask(Clerk(None), None, jobs.PASSAGE_ASPECT, DATA).value == "problem"
