"""scripts/eval_reading.py: label derivation, reply parsing, scoring, with a stub in place of the model."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import eval_reading as er  # noqa: E402


def test_follow_up_label():
    assert er.is_follow_up({"message": "what defences do they propose?", "topic_has": ["membership infer"]}) is True
    assert er.is_follow_up({"message": "How do Lip-reading systems work", "topic_has": ["lipreading"]}) is False
    assert er.is_follow_up({"message": "which is newest?", "topic_has": []}) is None


def test_parse_word():
    assert er.parse_word("\n\nWider.", er.KINDS) == "wider"
    assert er.parse_word("<think>\n\n</think>\n\nquestion", er.KINDS) == "question"
    assert er.parse_word("it is a question", er.KINDS) is None
    assert er.parse_word("", er.FOLLOW) is None


def test_sign_test_and_paired():
    assert er.sign_test(0, 0) == 1.0
    assert abs(er.sign_test(8, 0) - 2 / 256) < 1e-12
    assert er.sign_test(5, 5) == 1.0
    rows = [{"a": True, "b": False}, {"a": False, "b": True}, {"a": False, "b": True}, {"a": True, "b": True}, {"a": None, "b": True}]
    assert er.paired(rows, "a", "b")[:2] == (2, 1)
    assert er.accuracy(rows, "a") == (2, 4)


def test_replay_with_stub_model_and_fallback():
    conv = {"id": "c01", "turns": [
        {"message": "What are the central themes in the current anonymisation research?", "kind": "overview", "topic_has": ["anonymi"], "covered": True},
        {"message": "expand the search to include more sources", "kind": "wider", "topic_has": ["anonymi"], "covered": True},
        {"message": "what defences are proposed against it", "kind": "question", "topic_has": ["anonymi"], "covered": True},
    ]}
    replies = iter(["overview", "garbage", "continue", "question", "new"])
    rows = er.replay(conv, lambda prompt: (next(replies), 0.1, False))
    assert [r["rules_kind"] for r in rows] == ["overview", "wider", "question"]
    assert rows[1]["model_kind_unusable"] and rows[1]["model_kind"] == "wider"  # fell back to the rules
    assert rows[1]["model_follow"] is True and rows[2]["model_follow"] is False
    assert rows[1]["topic_so_far"] and rows[1]["shown"] is True
    assert [r["hybrid_asked"] for r in rows] == [False, False, True]
    assert rows[0]["gold_follow"] is None and rows[1]["gold_follow"] is True
