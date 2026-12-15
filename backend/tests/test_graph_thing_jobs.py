import importlib.util
import json
from argparse import Namespace
from pathlib import Path

import jsonschema
import pytest

from backend.clerk import GuardFailure, Result
from backend.graph import jobs
from backend.graph.things import LOOK_FOR, candidate_phrases, exact_only, kinds_for, sentence_of, wording

PASSAGE = ("We fine-tune BERT on the Penn Treebank using the Adam optimizer, and compare against a BiLSTM-CRF tagger. "
           "Results on SQuAD are reported in Table 2.")
FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "clerk_eval.json").read_text())
spec = importlib.util.spec_from_file_location("time_things", Path(__file__).parents[2] / "scripts" / "time_things.py")
tt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tt)


def m(surface, passage="p"):
    return {"surface": surface, "passage": passage}


def test_candidates_come_from_capitalised_runs_acronyms_and_cue_words():
    assert candidate_phrases(PASSAGE) == ["BERT", "Penn Treebank", "Adam optimizer", "BiLSTM-CRF tagger", "SQuAD"]
    assert candidate_phrases("We did this. In Table 3 and Figure 2 we show it.") == []
    assert len(candidate_phrases(" ".join(f"Model{n}X" for n in range(20)))) == 12
    assert candidate_phrases("In the Industrial Revolution of the late eighteenth century.") == ["Industrial Revolution"]


def test_wording_is_the_normalised_phrase_without_a_leading_article():
    assert wording("the Fine-tuned BERT.") == "fine tuned bert"
    assert wording("An LSTM") == "lstm"


def test_sentence_of_is_the_sentence_holding_the_offset():
    assert sentence_of(PASSAGE, PASSAGE.index("SQuAD")) == "Results on SQuAD are reported in Table 2."
    assert sentence_of(PASSAGE, 0).startswith("We fine-tune") and len(sentence_of("x" * 400, 5)) == 300


def test_look_for_groups_and_which_kinds_merge_by_wording_only():
    assert [(g["key"], g["on"]) for g in LOOK_FOR] == [("methods", True), ("data", True), ("sources", False)]
    assert kinds_for({"methods": True, "data": True, "sources": False}) == ("method", "problem", "dataset", "measure", "software")
    assert kinds_for({}) == kinds_for({"methods": True, "data": True})
    assert kinds_for({"methods": False, "data": False, "sources": True}) == ("source", "person", "place", "period")
    assert exact_only("dataset", "squad") and exact_only("person", "michel foucault") and exact_only("source", "ms 1234 fol 5")
    assert not exact_only("method", "bert fine tuning") and not exact_only("source", "the cairo genizah")


def test_pick_mentions_may_choose_only_listed_phrases_kinds_and_roles():
    d = jobs.pick_mentions_input(PASSAGE, ("method", "dataset"))
    assert d["candidates"] == candidate_phrases(PASSAGE) and d["kinds"] == ["method", "dataset"]
    schema = jobs.PICK_MENTIONS.schema_for(d)
    jsonschema.validate({"mentions": [{"n": 1, "kind": "method", "role": "uses"}]}, schema)
    for bad in ({"n": 6, "kind": "method", "role": "uses"}, {"n": 1, "kind": "person", "role": "uses"},
                {"n": 1, "kind": "method", "role": "invents"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({"mentions": [bad]}, schema)


def test_pick_mentions_guard_keeps_the_first_answer_per_phrase():
    d = jobs.pick_mentions_input(PASSAGE, ("method", "dataset"))
    out = jobs.PICK_MENTIONS.guard({"mentions": [{"n": 1, "kind": "method", "role": "uses"},
                                                 {"n": 1, "kind": "dataset", "role": "uses"},
                                                 {"n": 2, "kind": "dataset", "role": "uses"}]}, d)
    assert out == [{"surface": "BERT", "kind": "method", "role": "uses"},
                   {"surface": "Penn Treebank", "kind": "dataset", "role": "uses"}]
    with pytest.raises(GuardFailure):
        jobs.PICK_MENTIONS.guard({"mentions": [{"n": 9, "kind": "method", "role": "uses"}]}, d)


def test_without_a_model_there_are_no_mentions_and_no_phrases_means_no_call():
    d = jobs.pick_mentions_input(PASSAGE, ("method",))
    assert jobs.PICK_MENTIONS.fallback(d) == []
    assert jobs.PICK_MENTIONS.skip(jobs.pick_mentions_input("we did it.", ("method",))) == "no candidate phrases"
    assert jobs.PICK_MENTIONS.skip(d) == ""


def test_describe_mention_falls_back_to_its_sentence_and_limits_length():
    d = jobs.describe_mention_input("SQuAD", PASSAGE)
    assert d["sentence"] == "Results on SQuAD are reported in Table 2."
    assert jobs.DESCRIBE_MENTION.fallback(d) == d["sentence"]
    assert jobs.DESCRIBE_MENTION.guard({"line": "  A reading comprehension dataset.\nMore."}, d) == "A reading comprehension dataset."
    with pytest.raises(GuardFailure):
        jobs.DESCRIBE_MENTION.guard({"line": "word " * 26}, d)
    with pytest.raises(GuardFailure):
        jobs.DESCRIBE_MENTION.guard({"line": "  "}, d)


def test_same_thing_chooses_ids_from_at_most_eight_others():
    d = jobs.same_thing_input("method", m("BERT fine-tuning"), [m("fine-tuned BERT"), m("BERT fine-tuning"), m("LSTM")])
    assert [o["id"] for o in d["others"]] == [1, 2, 3] and d["anchor"]["wording"] == "bert fine tuning"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"same": [4]}, jobs.SAME_THING.schema_for(d))
    assert jobs.SAME_THING.guard({"same": [2, 1, 2]}, d) == [1, 2]
    assert jobs.SAME_THING.fallback(d) == [2]
    with pytest.raises(ValueError):
        jobs.same_thing_input("method", m("x"), [m(str(n)) for n in range(9)])


def test_kind_of_picks_one_candidate_or_zero_for_none():
    d = jobs.kind_of_input("method", m("RoBERTa fine-tuning"), [m("fine-tuning"), m("data augmentation")])
    schema = jobs.KIND_OF.schema_for(d)
    jsonschema.validate({"broader": 0}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"broader": 3}, schema)
    assert jobs.KIND_OF.guard({"broader": 1}, d) == 1 and jobs.KIND_OF.guard({"broader": 0}, d) == 0
    assert jobs.KIND_OF.fallback(d) == 0
    with pytest.raises(GuardFailure):
        jobs.KIND_OF.guard({"broader": 3}, d)


def test_every_fixture_answer_is_one_the_job_could_give():
    for case in FIXTURES["pick_mentions"]:
        d = jobs.pick_mentions_input(case["passage"], case["kinds"])
        assert all(e["surface"] in d["candidates"] and e["kind"] in case["kinds"] for e in case["expect"]), case["id"]
        jobs.PICK_MENTIONS.guard({"mentions": [{"n": d["candidates"].index(e["surface"]) + 1, "kind": e["kind"], "role": e["role"]}
                                               for e in case["expect"]]}, d)
    for case in FIXTURES["same_thing"]:
        d = jobs.same_thing_input(case["kind"], case["anchor"], case["others"])
        jsonschema.validate({"same": case["expect"]}, jobs.SAME_THING.schema_for(d))
    for case in FIXTURES["kind_of"]:
        d = jobs.kind_of_input(case["kind"], case["mention"], case["candidates"])
        jsonschema.validate({"broader": case["expect"]}, jobs.KIND_OF.schema_for(d))
    for case in FIXTURES["describe_mention"]:
        assert case["phrase"].lower() in case["passage"].lower(), case["id"]
    assert (len(FIXTURES["pick_mentions"]), len(FIXTURES["describe_mention"]),
            len(FIXTURES["same_thing"]), len(FIXTURES["kind_of"])) >= (12, 6, 10, 6)


def test_the_new_fixtures_are_written_for_the_set_and_a_third_are_traps_or_none():
    cases = [c for k in ("pick_mentions", "describe_mention", "same_thing", "kind_of") for c in FIXTURES[k]]
    assert all(c["licence"] == "CC0 1.0" and c["source"].startswith("https://") and c["group"] in ("plain", "trap") for c in cases)
    assert len({c["id"] for c in cases}) == len(cases)
    assert sum(c["group"] == "trap" for c in FIXTURES["same_thing"]) * 3 >= len(FIXTURES["same_thing"])
    assert sum(c["expect"] == 0 for c in FIXTURES["kind_of"]) * 3 >= len(FIXTURES["kind_of"])


def test_the_projection_uses_the_caps():
    hours = tt.project({"pick_mentions": 3.0, "describe_mention": 2.0, "same_thing": 4.0, "kind_of": 3.0})
    assert hours == pytest.approx((5 * 3 + 6 * 2 + 3 * 4 + 1 * 3) * 1000 / 3600)
    assert tt.project({"pick_mentions": 1.0, "describe_mention": 0, "same_thing": 0, "kind_of": 0},
                      papers=10, aspect_seconds_per_paper=36) == pytest.approx((5 + 36) * 10 / 3600)


def test_the_timing_script_uses_a_fresh_clerk_for_every_repeat(monkeypatch, capsys):
    made = []

    class FakeClerk:
        allow_cloud = False

        def __init__(self, manager):
            self.seen = set()
            made.append(self)

        def available(self):
            return True

        def run(self, job, data, timeout=None):
            key = json.dumps([job.name, data], sort_keys=True)
            hit, _ = key in self.seen, self.seen.add(key)
            return Result(None, "fallback", "not_needed") if hit else Result(None, "model", "", 2000)

    monkeypatch.setattr(tt, "Clerk", FakeClerk)
    monkeypatch.setattr(tt, "manager", lambda args: None)
    tt.run(Namespace(repeat=2, timeout=None, aspect_seconds_per_paper=10.0))
    out = capsys.readouterr().out
    assert len(made) == 8 and "none" in out and "with the aspect step" in out and "fits" in out


def test_the_timing_script_reports_fallback_time_and_warns_when_many_calls_fell_back(monkeypatch, capsys):
    class FakeClerk:
        allow_cloud = False

        def __init__(self, manager):
            pass

        def available(self):
            return True

        def run(self, job, data, timeout=None):
            if job.name == "same_thing":
                return Result(None, "fallback", "timeout", 3000)
            return Result(None, "fallback", "not_needed: one", 5) if job.name == "kind_of" else Result(None, "model", "", 1000)

    monkeypatch.setattr(tt, "Clerk", FakeClerk)
    monkeypatch.setattr(tt, "manager", lambda args: None)
    tt.run(Namespace(repeat=1, timeout=None, aspect_seconds_per_paper=0.0))
    out = capsys.readouterr().out
    n = len(FIXTURES["same_thing"])
    assert f"fallback time {3.0 * n:.1f} s" in out
    assert out.count("WARNING") == 1 and f"WARNING: {n} of {n} same_thing calls fell back" in out
