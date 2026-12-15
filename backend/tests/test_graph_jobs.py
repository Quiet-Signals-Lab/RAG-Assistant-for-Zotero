import json
from pathlib import Path

import jsonschema
import pytest

from backend.clerk import GuardFailure
from backend.graph import aspects, jobs

FIXTURES = Path(__file__).parent / "fixtures" / "clerk_eval.json"
CANDS = [
    {"id": "7:4", "text": "We report accuracy on the held-out set.", "section": "Results", "page": 6},
    {"id": "7:2", "text": "Our model is a CRF over token features.", "section": "3 Method", "page": 3},
    {"id": "7:3", "text": "We also tried an SVM.", "section": "3 Method", "page": 4},
]


@pytest.mark.parametrize("heading, aspect", [
    ("Introduction", "problem"), ("1 Introduction", "problem"), ("3.2 Methods", "method"),
    ("Materials and Methods", "method"), ("4 Experimental setup", "method"), ("Data and methods", "data"),
    ("Datasets", "data"), ("Participants", "data"), ("Results and discussion", "finding"),
    ("Conclusions", "finding"), ("Related work", None), ("Experiments", None), ("Background", None), ("", None),
])
def test_section_headings_map_to_aspects(heading, aspect):
    assert jobs.section_aspect(heading) == aspect


def test_passage_aspect_input_holds_text_and_heading_only():
    d = jobs.passage_aspect_input("  We  trained\na CRF.  " + "x" * 2000, "3 Method")
    assert set(d) == {"text", "section"} and d["section"] == "3 Method"
    assert d["text"].startswith("We trained a CRF. x") and len(d["text"]) == 1500


def test_passage_aspect_allows_only_the_listed_values_and_falls_back_to_the_heading():
    d = jobs.passage_aspect_input("We fine-tune BERT.", "Results")
    schema = jobs.PASSAGE_ASPECT.schema_for(d)
    jsonschema.validate({"aspect": "method"}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"aspect": "results"}, schema)
    assert jobs.PASSAGE_ASPECT.guard({"aspect": "data"}, d) == "data"
    with pytest.raises(GuardFailure):
        jobs.PASSAGE_ASPECT.guard({"aspect": "results"}, d)
    assert jobs.PASSAGE_ASPECT.fallback(d) == "finding"
    assert jobs.PASSAGE_ASPECT.fallback(jobs.passage_aspect_input("t", "Related work")) == "none"


def test_pick_input_numbers_at_most_five_passages_and_keeps_no_ids():
    d = jobs.pick_input("method", CANDS)
    assert d == {"aspect": "method", "passages": [{"text": c["text"], "section": c["section"]} for c in CANDS]}
    assert "7:2" not in json.dumps(d)
    many = jobs.pick_input("data", [{"text": "y" * 900, "section": ""}] * 7)
    assert len(many["passages"]) == 5 and len(many["passages"][0]["text"]) == 700


def test_pick_allows_a_listed_number_or_zero_and_falls_back_to_a_fitting_heading():
    d = jobs.pick_input("method", CANDS)
    schema = jobs.PICK_ASPECT_PASSAGE.schema_for(d)
    jsonschema.validate({"passage": 0}, schema)
    jsonschema.validate({"passage": 3}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"passage": 4}, schema)
    assert jobs.PICK_ASPECT_PASSAGE.guard({"passage": 2}, d) == 2
    assert jobs.PICK_ASPECT_PASSAGE.fallback(d) == 2
    assert jobs.PICK_ASPECT_PASSAGE.fallback(jobs.pick_input("data", CANDS)) == 0


def test_pick_with_no_candidates_asks_no_model():
    d = jobs.pick_input("finding", [])
    assert jobs.PICK_ASPECT_PASSAGE.skip(d) and jobs.PICK_ASPECT_PASSAGE.fallback(d) == 0


def test_caps_are_set_against_a_day_for_a_thousand_papers():
    assert [aspects.links_per_item_for(s) for s in (2.0, 4.0, 60.0)] == [8, 3, 1]
    assert aspects.day_projection(2.0, 2.0, links_per_item=8) == {"calls_per_paper": 20, "hours_for_1000": 11.1, "fits": True}
    assert aspects.day_projection(5.0, 5.0, links_per_item=8)["fits"] is False
    assert aspects.ASPECT_LINKS_PER_ITEM == aspects.links_per_item_for(aspects.SECONDS_PER_CALL)


def test_the_fixture_set_is_hand_checkable_and_leaves_the_model_room_to_help():
    fx = json.loads(FIXTURES.read_text())
    cases, picks = fx["passage_aspect"], fx["pick_aspect_passage"]
    assert len(cases) >= 20 and {c["expect"] for c in cases} == set(jobs.ASPECT_VALUES)
    assert len(picks) >= 12 and {c["aspect"] for c in picks} == set(jobs.ASPECTS)
    for c in cases + picks:
        assert c["source"].startswith("https://") and c["licence"] in ("CC BY 4.0", "CC0 1.0")
    for c in picks:
        assert 1 <= len(c["passages"]) <= 5 and 0 <= c["expect"] <= len(c["passages"])
    right = sum(jobs.PASSAGE_ASPECT.fallback(jobs.passage_aspect_input(c["text"], c["section"])) == c["expect"] for c in cases)
    assert 0 < right < len(cases)
    right = sum(jobs.PICK_ASPECT_PASSAGE.fallback(jobs.pick_input(c["aspect"], c["passages"])) == c["expect"] for c in picks)
    assert 0 < right < len(picks)
