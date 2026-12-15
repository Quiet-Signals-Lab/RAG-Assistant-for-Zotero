import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import eval_answers as ea  # noqa: E402


def labelled(n=30):
    """n conversations of 3 turns; every fifth turn is not covered."""
    return {"conversations": [{"id": f"c{i:02}", "turns": [{"message": f"q{i}.{j}", "kind": "question", "covered": (i * 3 + j) % 5 != 0}
                                                           for j in range(3)]} for i in range(n)]}


SESSIONS = {"b": {"createdAt": "2026-02", "messages": [{"role": "user", "content": "second"}, {"role": "assistant", "content": "x"}, {"role": "user", "content": "third"}]},
            "a": {"createdAt": "2026-01", "itemIds": [68], "messages": [{"role": "user", "content": "first"}]},
            "c": {"createdAt": "2026-03", "messages": [{"role": "assistant", "content": "no user message"}]}}


def test_the_dump_records_the_passage_with_its_context_as_the_text_the_model_read():
    conv = {"id": "c", "item_ids": [], "turns": [{"message": "q", "kind": "question", "covered": True}]}
    out = {"summary": "a", "snippets": [{"citation_id": 1, "snippet": "mid", "context": "before mid after"},
                                        {"citation_id": 2, "snippet": "alone"}]}
    passages = ea.turn_record(conv, 0, out, 1.0)["passages"]
    assert [p["text"] for p in passages] == ["before mid after", "alone"]


def test_selection_is_deterministic_takes_whole_conversations_and_all_real_messages():
    plan = ea.select(SESSIONS, labelled(), seed=3)
    assert plan == ea.select(SESSIONS, labelled(), seed=3)
    assert plan != ea.select(SESSIONS, labelled(), seed=4)
    real = [c for c in plan if c["id"].startswith("real-")]
    assert [[t["message"] for t in c["turns"]] for c in real] == [["first"], ["second", "third"]]  # by date, as separate sessions
    assert real[0]["item_ids"] == ["68"]
    chosen = [c for c in plan if not c["id"].startswith("real-")]
    assert all(len(c["turns"]) == 3 for c in chosen)  # whole conversations
    covered = sum(t["covered"] for c in chosen for t in c["turns"])
    assert 40 <= covered <= 43 and 13 <= sum(not t["covered"] for c in chosen for t in c["turns"]) <= 16


class Bot:
    """Answers each turn from a script; remembers what it was asked."""
    def __init__(self, fail_on=None):
        self.asked, self.fail_on = [], fail_on

    def chat(self, message, filter_item_ids=None, session_id=None):
        self.asked.append((message, filter_item_ids, session_id))
        if message == self.fail_on:
            return {"summary": "Model Response Failed\n\nThe model could not answer."}
        return {"summary": f"Answer to {message} [1].", "reading": {"kind": "question", "topic": message},
                "citations": [{"id": 1, "title": "T", "authors": "A", "year": "2020", "item_key": "K", "pdf_path": "/private/x.pdf"}],
                "snippets": [{"citation_id": 1, "snippet": "Passage text.", "title": "T", "page": 4}]}


def test_the_dump_saves_each_turn_resumes_and_replays_a_cut_short_conversation_whole():
    plan = [{"id": "c1", "item_ids": ["7"], "turns": [{"message": "a", "kind": None, "covered": None}, {"message": "b", "kind": None, "covered": None}]},
            {"id": "c2", "item_ids": [], "turns": [{"message": "c", "kind": None, "covered": None}]}]
    dump, saves = {"plan": plan, "turns": []}, []
    bot = Bot()
    ea.replay(bot, plan, dump, lambda d: saves.append(len(d["turns"])), log=lambda *a: None)
    assert saves == [1, 2, 3] and bot.asked[0] == ("a", ["7"], "answers-c1") and bot.asked[2][1] is None
    first = dump["turns"][0]
    assert first["id"] == "c1-t0" and first["sources"] == [{"id": 1, "title": "T", "authors": "A", "year": "2020", "item_key": "K"}]  # no file paths
    assert first["passages"] == [{"source": 1, "title": "T", "page": 4, "text": "Passage text."}]
    dump["turns"] = dump["turns"][:1]  # killed after c1's first turn: c1 is asked again from its start, c2 too
    bot = Bot()
    ea.replay(bot, plan, dump, lambda d: None, log=lambda *a: None)
    assert [m for m, _, _ in bot.asked] == ["a", "b", "c"] and len(dump["turns"]) == 3
    bot = Bot()
    ea.replay(bot, plan, dump, lambda d: None, log=lambda *a: None)
    assert bot.asked == []  # all there: nothing asked


def test_a_failed_answer_is_not_kept_and_repeated_failures_stop_the_run():
    plan = [{"id": f"c{i}", "item_ids": [], "turns": [{"message": "bad", "kind": None, "covered": None}]} for i in range(3)]
    dump = {"turns": []}
    with pytest.raises(SystemExit):
        ea.replay(Bot(fail_on="bad"), plan, dump, lambda d: None, log=lambda *a: None)
    assert dump["turns"] == []


def test_sentences_and_their_citations_are_found_in_a_small_answer():
    answer = ("Ging et al. [1] argue that models infer traits. They also test e.g. age [2][3].\n"
              "- A list item without a source.\n"
              "The result held. [4]\n"
              "A sixth source [6] was cited earlier.")
    rows = ea.sentence_rows(answer, {1, 2, 3, 4})
    assert [r["text"] for r in rows] == ["Ging et al. [1] argue that models infer traits.", "They also test e.g. age [2][3].",
                                         "- A list item without a source.", "The result held. [4]", "A sixth source [6] was cited earlier."]
    assert [r["cites"] for r in rows] == [[1], [2, 3], [], [4], [6]]
    assert [r["labelable"] for r in rows] == [True, True, False, True, False]  # [6] had no passage this turn
    assert ea.claim_text("- **Models** infer traits [1][2].") == "Models infer traits."


def test_a_number_written_after_the_full_stop_stays_with_the_sentence_it_closes():
    answer = "The first used one corpus. [1] The second used three. [2][3] A third [4] used none. [5] argues otherwise."
    assert ea.split_sentences(answer) == ["The first used one corpus. [1]", "The second used three. [2][3]",
                                          "A third [4] used none.", "[5] argues otherwise."]
    assert ea.split_sentences("[1] Ging et al. open the answer.") == ["[1] Ging et al. open the answer."]


def dump_with(*answers):
    """A dump of one conversation of the given answers. Every turn has two passages, one for source 1 and one for source 2."""
    turns = [{"id": f"c1-t{i}", "conversation": "c1", "index": i, "message": f"question {i}", "answer": a, "kind": "question", "covered": True,
              "checker_score": 0.987,  # a trap: nothing like this may reach the sheet
              "sources": [{"id": 1, "title": "Paper one", "authors": "Ng", "year": "2020"}, {"id": 2, "title": "Paper two", "authors": "Li", "year": "2021"}],
              "passages": [{"source": 1, "title": "Paper one", "page": 3, "text": "Alpha passage. See https://example.org/x for more."},
                           {"source": 2, "title": "Paper two", "page": None, "text": "Beta passage <b>&</b>."}]} for i, a in enumerate(answers)]
    return {"made": "2026-12-14", "turns": turns}


def test_the_sheet_is_self_contained_blind_and_its_ids_match_the_dump():
    dump = dump_with("First claim [1]. Second claim [2]. A claim with no source.", "Only one [1].", "Third [1][2].")
    html = ea.build_sheet(dump, cap=250, seed=1)
    assert "http" not in html and "<link" not in html and "src=" not in html and "@import" not in html
    assert "0.987" not in html and "checker" not in html.lower() and "covered" not in html and "entail" not in html.lower()
    data = json.loads(re.search(r'id="data">(.*?)</script>', html, re.S).group(1))
    assert data["dump"] == ea.dump_id(dump) and len(data["items"]) == 3
    turn_ids = {t["id"] for t in dump["turns"]}
    for it in data["items"]:
        assert it["id"] in turn_ids
        for s in it["sentences"]:
            assert s["labelable"] == bool(s["cites"])
            assert all(n in it["passages"] for n in s["cites"] if s["labelable"])
        assert {p["n"] for p in it["passage_list"]} == {1, 2}
    assert "<b>" not in html  # passage text cannot close a script or add markup
    # the web address in a passage survives the round trip through the escape
    assert "https://example.org/x" in data["items"][0]["passage_list"][0]["text"] + data["items"][1]["passage_list"][0]["text"] + data["items"][2]["passage_list"][0]["text"]


def test_the_sheet_keeps_whole_answers_up_to_the_cap_and_real_messages_first():
    dump = dump_with(*["One [1]. Two [2]. Three [1]. Four [2]."] * 10)
    dump["turns"][9]["conversation"] = "real-1"
    items = ea.sheet_items(dump, cap=12, seed=5)
    assert sum(s["labelable"] for it in items for s in it["sentences"]) == 12  # three whole answers of four
    assert "c1-t9" in {it["id"] for it in items}
    assert [it["id"] for it in ea.sheet_items(dump, 12, 5)] == [it["id"] for it in items]
    nothing = dump_with("Not covered.")
    nothing["turns"][0]["passages"] = []
    assert ea.sheet_items(nothing, 250, 0) == []


def test_metrics_on_a_hand_made_table():
    # 6 supported (score high) and 4 unsupported: 5 of 6 pass, 1 of 4 passes wrongly
    y = [1, 1, 1, 1, 1, 1, 0, 0, 0, 0]
    s = [.9, .9, .8, .7, .6, .2, .7, .3, .2, .1]
    m = ea.metrics([bool(a) for a in y], s, 0.5)
    assert (m["tp"], m["fn"], m["fp"], m["tn"]) == (5, 1, 1, 3)
    assert m["sensitivity"] == round(5 / 6, 3) and m["specificity"] == 0.75 and m["balanced_accuracy"] == round((5 / 6 + .75) / 2, 3)
    po, pe = 0.8, (6 * 6 + 4 * 4) / 100
    assert m["kappa"] == round((po - pe) / (1 - pe), 3)  # 0.583
    assert ea.metrics([True, False], [0.9, 0.1], 0.5)["kappa"] == 1.0
    assert ea.metrics([True, True], [0.9, 0.1], 0.5)["specificity"] is None  # no unsupported pair: not a number
    th = ea.tune([bool(a) for a in y], s)
    assert ea.metrics([bool(a) for a in y], s, th)["balanced_accuracy"] >= m["balanced_accuracy"]
    assert ea.wilson(8, 10) == [0.49, 0.94] and ea.wilson(0, 0) is None


def test_the_checkers_are_scored_on_labels_with_the_halves_split_by_answer():
    dump = dump_with(*["Good one [1]. Bad one [2]."] * 8)
    labels = {"dump": ea.dump_id(dump), "sentences": {}}
    for t in dump["turns"]:
        labels["sentences"][f"{t['id']}#0"] = {"support": "full", "citation": "right"}
        labels["sentences"][f"{t['id']}#1"] = {"support": "none", "citation": "wrong_none"}
    labels["sentences"]["gone-t0#0"] = {"support": "full"}  # an id from another dump
    rows, lost = ea.label_pairs(dump, labels)
    assert len(rows) == 16 and lost == 1
    assert rows[0]["claim"] == "Good one." and rows[0]["passages"] == ["Alpha passage. See https://example.org/x for more."]
    stub = lambda batch: [1.0 if "Alpha" in p else 0.0 for p, _ in batch]  # a checker that is always right
    scores = ea.score_rows(rows, stub)
    tune_set, test_set = ea.split_halves([r["turn"] for r in rows], seed=2)
    assert not tune_set & test_set and len(tune_set | test_set) == 8
    result = ea.evaluate(rows, {"stub": scores, "coin": [0.5] * len(rows)}, seed=2)
    assert result["stub"]["reaches_075"] and result["stub"]["n"] == 8 and result["stub"]["kappa"] == 1.0
    assert not result["coin"]["reaches_075"]
    partial = dict(labels, sentences={f"{dump['turns'][0]['id']}#0": {"support": "partial"}})
    rows, _ = ea.label_pairs(dump, partial)
    assert rows[0]["support"] == "partial" and ea.evaluate(rows, {"stub": ea.score_rows(rows, stub)}, 0)["stub"]["n"] == 0
