"""scripts/eval_sources.py: the pure functions, with hand-made rows and a stub clerk in place of the model."""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import eval_sources as es  # noqa: E402


def row(conv, turn, source, gold, covered, score, keep, secs=1.0, via="model", reason=""):
    return {"conversation": conv, "turn": turn, "source": source, "gold": gold, "covered": covered, "score": score,
            "keep": keep, "seconds": secs, "via": via, "reason": reason, "question": "q", "title": "t", "passage": "p"}


# Dev (c01-c40): turn c01/0 answered by a1 (kept) and not a2 (removed), a3 timed out and kept;
# c02/0 is not covered: b1 removed, b2 removed; c03/0 answered by c1, which the model wrongly removes;
# c04/0 is not covered and has no sources. Held (c41): d1 answered and kept.
DEV_ROWS = [
    row("c01", 0, 1, True, True, 3.0, True, secs=1.0),
    row("c01", 0, 2, False, True, -0.5, False, secs=2.0),
    row("c01", 0, 3, False, True, None, True, secs=8.0, via="fallback", reason="timeout"),
    row("c02", 0, 1, False, False, -2.0, False, secs=1.5),
    row("c02", 0, 2, False, False, 2.0, False, secs=1.0),
    row("c03", 0, 1, True, True, 6.0, False, secs=1.0),
]
HELD_ROWS = [row("c41", 0, 1, True, True, 1.0, True, secs=1.2)]
DEV_TURNS = [
    {"conversation": "c01", "turn": 0, "covered": True, "has_gold": True, "sources": 3},
    {"conversation": "c02", "turn": 0, "covered": False, "has_gold": False, "sources": 2},
    {"conversation": "c03", "turn": 0, "covered": True, "has_gold": True, "sources": 1},
    {"conversation": "c04", "turn": 0, "covered": False, "has_gold": False, "sources": 0},
]
HELD_TURNS = [{"conversation": "c41", "turn": 0, "covered": True, "has_gold": True, "sources": 1}]


class Stub:
    """Stands in for the Clerk: counts the calls it is asked to make."""

    def __init__(self, keep=True, source="model", reason=""):
        self.calls, self.keep, self.source, self.reason = 0, keep, source, reason

    def model(self):
        return "stub/m"

    def run(self, job, data):
        self.calls += 1
        return SimpleNamespace(value=self.keep, source=self.source, reason=self.reason, ms=120, model="stub/m", raw="yes")


def test_a_source_is_judged_by_its_best_passage():
    snips = [{"snippet": "x"}, {"snippet": "y"}, {"snippet": "z"}]
    assert es.best_passage(snips, {"x": 1.0, "y": 3.0}) == ({"snippet": "y"}, 3.0)  # z has no score: ranks last
    assert es.best_passage([{"snippet": "p"}, {"snippet": "q"}], {"q": -1.0}) == ({"snippet": "q"}, -1.0)
    assert es.best_passage(snips, {}) == ({"snippet": "x"}, None)  # all None: the first one
    assert es.best_passage(snips, {"y": 0.5}) == ({"snippet": "y"}, 0.5)


def test_the_bands_and_groups():
    assert [es.band_of(s) for s in (-2.0, 0.0, 1.8, 5.4, None)] == ["[floor, 0)", "[0, 1.8)", "[1.8, 5.4)", "5.4 and up", "no score"]
    assert es.group_of_source(row("c01", 0, 1, True, False, 0.0, True)) == "answers"  # a gold source counts as answering
    assert es.group_of_source(row("c01", 0, 1, False, False, 0.0, True)) == "uncovered"
    assert es.group_of_source(row("c01", 0, 1, False, True, 0.0, True)) == "other"


def test_dev_and_held_split_by_conversation_id():
    assert es.split_of("c01") == "dev" and es.split_of("c40") == "dev"
    assert es.split_of("c41") == "held" and es.split_of("c60") == "held"


def test_table_1_and_2_on_known_rows():
    t = es.report_tables(DEV_ROWS, DEV_TURNS)
    assert t["by_group"] == {"answers": {"sources": 2, "removed": 1, "share": 0.5},
                             "uncovered": {"sources": 2, "removed": 2, "share": 1.0},
                             "other": {"sources": 2, "removed": 1, "share": 0.5}}
    assert t["by_band"]["[floor, 0)"] == {"answers": {"sources": 0, "removed": 0, "share": None},
                                          "uncovered": {"sources": 1, "removed": 1, "share": 1.0},
                                          "other": {"sources": 1, "removed": 1, "share": 1.0}}
    assert t["by_band"]["[1.8, 5.4)"]["answers"] == {"sources": 1, "removed": 0, "share": 0.0}
    assert t["by_band"]["[1.8, 5.4)"]["uncovered"] == {"sources": 1, "removed": 1, "share": 1.0}
    assert t["by_band"]["5.4 and up"]["answers"] == {"sources": 1, "removed": 1, "share": 1.0}
    assert t["by_band"]["no score"]["other"] == {"sources": 1, "removed": 0, "share": 0.0}
    assert t["by_band"]["[0, 1.8)"]["other"]["sources"] == 0


def test_table_3_rules_on_known_rows():
    rules = es.report_tables(DEV_ROWS, DEV_TURNS)["rules"]
    # ask only below 0.0: a2, a3 (no score) and b1 are asked; the model removes a2 and b1
    assert rules["0.0"] == {"asked_per_turn": 0.75, "answers_removed": 0, "answers_total": 2, "answers_removed_share": 0.0,
                            "uncovered_sources_removed": 1, "uncovered_sources_total": 2, "uncovered_removed_share": 0.5,
                            "gold_turns_lost": 0, "uncovered_turns_left_empty": 0, "uncovered_turns_with_sources": 1,
                            "covered_turns_left_empty": 0, "covered_turns_with_sources": 2, "seconds_per_turn": 2.875}
    # ask only below 5.4: c1 (score 6.0) is kept without a call, so the wrong removal is avoided
    assert rules["5.4"]["answers_removed"] == 0 and rules["5.4"]["answers_removed_share"] == 0.0
    assert rules["5.4"]["uncovered_removed_share"] == 1.0 and rules["5.4"]["uncovered_turns_left_empty"] == 1
    assert rules["5.4"]["asked_per_turn"] == 1.25 and rules["5.4"]["seconds_per_turn"] == 3.375
    # ask everything: c1 is removed, which loses the only answering source of c03
    assert rules["inf"] == {"asked_per_turn": 1.5, "answers_removed": 1, "answers_total": 2, "answers_removed_share": 0.5,
                            "uncovered_sources_removed": 2, "uncovered_sources_total": 2, "uncovered_removed_share": 1.0,
                            "gold_turns_lost": 1, "uncovered_turns_left_empty": 1, "uncovered_turns_with_sources": 1,
                            "covered_turns_left_empty": 1, "covered_turns_with_sources": 2, "seconds_per_turn": 3.625}


def test_dev_and_held_together_count_all_turns():
    t = es.report_tables(DEV_ROWS + HELD_ROWS, DEV_TURNS + HELD_TURNS)
    assert t["by_group"]["answers"] == {"sources": 3, "removed": 1, "share": 0.333}
    inf = t["rules"]["inf"]
    assert inf["asked_per_turn"] == 1.4 and inf["covered_turns_left_empty"] == 1 and inf["covered_turns_with_sources"] == 3
    assert inf["seconds_per_turn"] == 3.14 and inf["gold_turns_lost"] == 1


def test_calls_are_counted_by_how_they_were_made():
    calls = es.report_tables(DEV_ROWS, DEV_TURNS)["calls"]
    assert (calls["calls"], calls["model"], calls["fallback"], calls["fallback_reasons"]) == (6, 5, 1, {"timeout": 1})
    assert calls["median_s"] == 1.25 and calls["p95_s"] == 8.0  # sorted 1, 1, 1, 1.5, 2, 8


def test_unasked_rows_are_left_out_of_the_report():
    assert es.report_tables([{**DEV_ROWS[0], "keep": None}], [])["by_group"]["answers"]["sources"] == 0


def test_turn_rows_take_each_source_s_best_passage():
    out = {"reading": {"topic": "anonymisation"},
           "citations": [{"id": 1, "item_key": "K1", "title": "T1"}, {"id": 2, "item_key": "K2", "title": "T2"}],
           "snippets": [{"citation_id": 1, "snippet": "a", "title": "T1"}, {"citation_id": 1, "snippet": "b", "title": "T1"},
                        {"citation_id": 2, "snippet": "c", "title": "T2"}]}
    label = {"message": "m", "kind": "question", "gold": ["K2"], "covered": True}
    rows, turn = es.turn_rows("c01", 0, label, out, {"a": 0.5, "b": 2.0, "c": -1.0})
    assert [(r["source"], r["passage"], r["score"], r["n_passages"], r["gold"]) for r in rows] == [
        (1, "b", 2.0, 2, False), (2, "c", -1.0, 1, True)]
    assert rows[0]["question"] == "anonymisation" and rows[0]["title"] == "T1" and rows[0]["item_key"] == "K1"
    assert turn == {"conversation": "c01", "turn": 0, "covered": True, "has_gold": True, "sources": 2}


def test_scores_are_noted_for_the_last_call_of_the_turn():
    class Bot:
        def _with_linked(self, *args, **kwargs):
            return ["a", "b"], [{}, {}], [0.5, 2], []

    bot, noted = Bot(), {}
    es.note_scores(bot, noted)
    assert bot._with_linked() == (["a", "b"], [{}, {}], [0.5, 2], [])
    assert noted["scores"] == {"a": 0.5, "b": 2.0}


def test_a_second_ask_with_the_same_prompt_asks_nothing_and_a_changed_prompt_asks_again(tmp_path):
    rows = [{**DEV_ROWS[0], "question": "q1"}, {**DEV_ROWS[1], "question": "q2"}]
    stub = Stub()
    first = es.ask_rows(rows, es.clerk_jobs.KEEP_SOURCE, stub, tmp_path, log=lambda *a: None)
    assert stub.calls == 2 and [r["keep"] for r in first] == [True, True] and not first[0]["cached"]
    second = es.ask_rows(rows, es.clerk_jobs.KEEP_SOURCE, stub, tmp_path, log=lambda *a: None)
    assert stub.calls == 2 and all(r["cached"] for r in second) and second[0]["seconds"] == 0.12
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Q: {question}\nP: {title}\n{passage}\nyes or no")
    es.ask_rows(rows, es.keep_job(str(prompt)), stub, tmp_path, log=lambda *a: None)
    assert stub.calls == 4


def test_fallbacks_are_not_cached(tmp_path):
    rows = [{**DEV_ROWS[2], "question": "q"}]
    stub = Stub(keep=True, source="fallback", reason="timeout")
    es.ask_rows(rows, es.clerk_jobs.KEEP_SOURCE, stub, tmp_path, log=lambda *a: None)
    es.ask_rows(rows, es.clerk_jobs.KEEP_SOURCE, stub, tmp_path, log=lambda *a: None)
    assert stub.calls == 2 and list(tmp_path.glob("*.json")) == []
