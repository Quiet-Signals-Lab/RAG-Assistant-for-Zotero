import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from eval_turns import NOTHING, score_turn, summarise, sweep  # noqa: E402


def out(kind, topic, keys=()):
    return {"reading": {"kind": kind, "topic": topic}, "citations": [{"item_key": k} for k in keys]}


def test_a_turn_is_scored_on_its_kind_its_topic_and_a_paper_that_answers_it():
    turn = {"message": "themes?", "kind": "overview", "topic_has": ["anonymi", "multitask"], "gold": ["A"]}
    row = score_turn(turn, out("question", "LLM de-anonymization and multi-task learning", ["B", "A"]), 3.0)
    assert (row["kind_ok"], row["topic_ok"], row["gold_hit"], row["best"]) == (False, True, True, 3.0)
    assert score_turn(turn, out("overview", "privacy", ["B"]), 3.0)["topic_ok"] is False
    assert score_turn(turn, out("overview", "privacy", ["B"]), 3.0)["gold_hit"] is False
    # no gold named, or a gold key that has left the library: not judged, not a crash
    assert score_turn({"message": "m", "kind": "wider"}, out("wider", "t"), None)["gold_hit"] is None
    assert score_turn({**turn, "gold": ["GONE"]}, out("overview", "anonymisation multitask"), 1.0)["gold_hit"] is False


def test_the_sweep_counts_refusals_among_questions_the_library_does_and_does_not_cover():
    rows = [{"kind": "question", "covered": False, "best": -5.0}, {"kind": "question", "covered": False, "best": -1.0},
            {"kind": "overview", "covered": True, "best": -3.0}, {"kind": "question", "covered": True, "best": 4.0},
            {"kind": "question", "covered": False, "best": NOTHING},  # nothing found at all: refused at any floor
            {"kind": "wider", "covered": True, "best": -9.0}, {"kind": "sources", "covered": True, "best": None}]
    assert sweep(rows, [-2.0]) == [{"floor": -2.0, "refused_uncovered": round(2 / 3, 3), "refused_covered": 0.5}]
    assert sweep([], [-2.0]) == [{"floor": -2.0, "refused_uncovered": None, "refused_covered": None}]


def test_the_summary_names_the_confusions():
    turn = {"message": "m", "kind": "wider", "topic_has": []}
    rows = [score_turn(turn, out("question", "t"), None), score_turn(turn, out("wider", "t"), None)]
    s = summarise(rows)
    assert s["kind"] == 0.5 and s["confusions"] == {"wider read as question": 1} and s["per_kind"]["wider"] == {"n": 2, "kind": 0.5}


def test_floors_are_read_from_lo_hi_step():
    from eval_turns import parse_floors
    assert parse_floors("-1:1:0.5") == [-1.0, -0.5, 0.0, 0.5, 1.0]
