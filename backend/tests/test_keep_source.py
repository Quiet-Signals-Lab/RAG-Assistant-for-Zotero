"""KEEP_SOURCE: a model may only veto a source; every other outcome keeps it."""

import time

from backend import clerk_jobs
from backend.clerk import Clerk


class _Manager:
    """A provider manager that replies with the queued strings, or fails (as in test_turn.py)."""
    active_provider_id = "ollama"

    def __init__(self, *replies, error=None, delay=0.0):
        self.replies, self.error, self.delay, self.sent = list(replies), error, delay, []

    def get_active_model(self):
        return "qwen3:4b-instruct-2507-q4_K_M"

    def get_active_provider(self):
        return type("P", (), {"requires_api_key": False})()

    def chat(self, messages, **kwargs):
        self.sent.append(messages)
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        return type("R", (), {"content": self.replies.pop(0)})()


DATA = clerk_jobs.keep_source_input("how does dropout reduce overfitting?", "Dropout in practice", "We drop units at random.")


def _keep(*reply, **manager):
    result = Clerk(_Manager(*reply, **manager)).run(clerk_jobs.KEEP_SOURCE, DATA)
    return result.value, result.source, result.reason


def test_a_yes_keeps_the_source_and_a_no_removes_it():
    assert _keep('{"keep": "yes"}') == (True, "model", "")
    assert _keep('{"keep": "no"}') == (False, "model", "")


def test_any_other_reply_a_timeout_an_error_or_no_model_keeps_the_source():
    assert _keep('{"keep": "maybe"}', '{"keep": "maybe"}') == (True, "fallback", "malformed")
    assert _keep("no", "no") == (True, "fallback", "malformed")  # a bare word is not the JSON the clerk asks for
    value, source, reason = _keep([], error=RuntimeError("server down"))
    assert (value, source) == (True, "fallback") and reason.startswith("provider_error")
    slow = Clerk(_Manager('{"keep": "no"}', delay=0.5))
    timed_out = slow.run(clerk_jobs.KEEP_SOURCE, DATA, timeout=0.05)
    assert (timed_out.value, timed_out.reason) == (True, "timeout")
    none = Clerk(None).run(clerk_jobs.KEEP_SOURCE, DATA)
    assert (none.value, none.reason) == (True, "no_model")


def test_the_frozen_prompt_is_sent_with_the_question_title_and_passage():
    manager = _Manager('{"keep": "yes"}')
    Clerk(manager).run(clerk_jobs.KEEP_SOURCE, DATA)
    prompt = manager.sent[-1][1].content
    assert "Question: how does dropout reduce overfitting?\n" in prompt
    assert "Paper: Dropout in practice\n" in prompt
    assert "Passage: We drop units at random.\n" in prompt
    assert "Answer with exactly one word: yes or no. /no_think\n\nReply with one JSON object" in prompt


def test_keep_source_input_collapses_whitespace_and_cuts_the_passage_at_1600_characters():
    out = clerk_jobs.keep_source_input("  how\n does   it  work ", "  A   title ", "word " * 1000)
    assert out["question"] == "how does it work"
    assert out["title"] == "A title"
    assert len(out["passage"]) == 1600 and "  " not in out["passage"]


def test_an_empty_title_is_untitled_in_the_prompt():
    prompt = clerk_jobs.KEEP_SOURCE.prompt(clerk_jobs.keep_source_input("q", "", "p"))
    assert "Paper: Untitled\n" in prompt
