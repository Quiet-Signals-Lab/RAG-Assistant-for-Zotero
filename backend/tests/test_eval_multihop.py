import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from eval_multihop import build_report, remember_chunks, row_for  # noqa: E402


def row(id, type, way, found, missing, pfound, pmissing, sources, fixed=False, via=()):
    return {"id": id, "type": type, "way": way, "gold_found": found, "gold_missing": missing,
            "passages_found": pfound, "passages_missing": pmissing, "sources": sources,
            "fixed_reply": fixed, "via_graph": list(via)}


def test_a_chat_result_becomes_a_row_with_gold_papers_passages_and_links_found():
    question = {"id": "m01", "type": "builds_on", "gold": ["A", "B"], "gold_passages": ["1:0", "2:3"]}
    chunks = {"first passage": "1:0", "second passage": "5:1"}
    result = {"citations": [{"id": 1, "item_key": "A"}, {"id": 2, "item_key": "C"}],
              "snippets": [{"citation_id": 1, "snippet": "first passage"},
                           {"citation_id": 2, "snippet": "second passage", "via": "graph"},
                           {"citation_id": 2, "snippet": "not remembered"}]}
    r = row_for(question, "on", result, chunks)
    assert r == {"id": "m01", "type": "builds_on", "way": "on", "sources": 2,
                 "gold_found": ["A"], "gold_missing": ["B"], "passages_found": ["1:0"], "passages_missing": ["2:3"],
                 "via_graph": ["C"], "fixed_reply": False}
    # the app's fixed reply: no citations, no snippets, and the flag set
    fixed = row_for(question, "off", {"from_app": True, "citations": [], "snippets": []}, {})
    assert (fixed["fixed_reply"], fixed["sources"], fixed["gold_missing"]) == (True, 0, ["A", "B"])


def test_the_chunk_map_is_kept_from_the_search_and_the_role_search():
    class Bot:
        def _with_linked(self, *args, **kwargs):
            return ["x text", "y text"], [{"item_id": 1, "chunk_idx": 0}, {"item_id": 2, "chunk_idx": 4}], [1.0, 0.5], set()

        def _by_lens(self, subject, lens, docs, metas):
            return ["z text"], [{"item_id": 3, "chunk_idx": 2}]

    bot = Bot()
    chunks = remember_chunks(bot)
    bot._with_linked("q")
    bot._by_lens("s", ["limitations"], [], [])
    assert chunks == {"x text": "1:0", "y text": "2:4", "z text": "3:2"}


def test_the_report_numbers_match_the_hand_worked_ones():
    rows = [
        row("q1", "says_about", "off", ["A"], ["B"], ["p1"], ["p2"], 2),
        row("q2", "builds_on", "off", [], ["C"], [], ["p3"], 0, fixed=True),
        row("q3", "shared_work", "off", ["D", "E"], [], ["p4"], ["p5"], 3),
        row("q1", "says_about", "on", ["A", "B"], [], ["p1", "p2"], [], 3, via=["B"]),
        row("q2", "builds_on", "on", ["C"], [], ["p3"], [], 1, via=["C"]),
        row("q3", "shared_work", "on", ["D"], ["E"], ["p4"], ["p5"], 3),
    ]
    report = build_report(rows)
    assert report["off"]["overall"] == {"questions": 3, "any_gold_found": 2, "all_gold_found": 1,
                                        "gold_papers_share": 0.6, "gold_passages_share": 0.4,
                                        "fixed_reply": 1, "mean_sources": 1.667}
    assert report["off"]["per_type"]["builds_on"] == {"questions": 1, "any_gold_found": 0, "all_gold_found": 0,
                                                      "gold_papers_share": 0.0, "gold_passages_share": 0.0,
                                                      "fixed_reply": 1, "mean_sources": 0.0}
    assert report["on"]["overall"] == {"questions": 3, "any_gold_found": 3, "all_gold_found": 2,
                                       "gold_papers_share": 0.8, "gold_passages_share": 0.8,
                                       "fixed_reply": 0, "mean_sources": 2.333}
    assert report["on"]["per_type"]["shared_work"]["gold_papers_share"] == 0.5
    assert report["paired"] == {"more": ["q1", "q2"], "fewer": ["q3"], "same": [], "gold_found_on_via_graph": 2}


def test_the_paired_comparison_sorts_questions_into_more_fewer_and_same():
    rows = [row("a", "says_about", "off", ["A"], ["B"], [], [], 1), row("a", "says_about", "on", ["A", "B"], [], [], [], 2),
            row("b", "says_about", "off", ["C"], [], [], [], 1), row("b", "says_about", "on", ["C"], [], [], [], 1),
            row("c", "says_about", "off", ["D", "E"], [], [], [], 2), row("c", "says_about", "on", ["D"], ["E"], [], [], 2)]
    assert build_report(rows)["paired"] == {"more": ["a"], "fewer": ["c"], "same": ["b"], "gold_found_on_via_graph": 0}
