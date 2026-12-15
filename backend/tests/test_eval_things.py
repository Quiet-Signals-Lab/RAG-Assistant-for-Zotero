import csv
import importlib.util
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from backend.graph.store import GraphStore, Mention


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parents[2] / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ec, jt = load("eval_clerk"), load("judge_things")


def test_a_pick_is_right_only_with_the_same_phrases_kinds_and_roles():
    want = [{"surface": "BERT", "kind": "method", "role": "uses"}]
    assert ec.pick_right([{"surface": "bert", "kind": "method", "role": "uses"}], want) is True
    assert ec.pick_right([{"surface": "BERT", "kind": "method", "role": "mentions"}], want) is False
    assert ec.pick_right([], want) is False and ec.pick_right([], []) is True


def test_pair_churn_is_the_share_of_together_pairs_that_changed():
    a = {"m1": "g1", "m2": "g1", "m3": "g1", "m4": "g2"}
    b = {"m1": "x", "m2": "x", "m3": "y", "m4": "z", "m5": "x"}
    assert jt.pair_churn(a, b) == pytest.approx(2 / 3)
    assert jt.pair_churn(a, a) == 0.0 and jt.pair_churn({"m1": "g"}, {"m1": "h"}) == 0.0


def test_groups_are_sampled_by_kind_and_size():
    groups = {"g2": ("method", ["a", "b"]), "g3": ("method", ["c", "d", "e"]), "g9": ("method", [str(i) for i in range(9)]),
              "g1": ("method", ["z"]), "d2": ("dataset", ["p", "q"])}
    assert jt.stratify(groups) == {("dataset", "2"): ["d2"], ("method", "2"): ["g2"], ("method", "3-5"): ["g3"], ("method", "6+"): ["g9"]}


def test_the_thing_jobs_are_scored_against_their_fallbacks_with_a_mocked_clerk(monkeypatch, tmp_path, capsys):
    class FakeClerk:
        allow_cloud = False

        def __init__(self, _):
            pass

        def available(self):
            return True

        def model(self):
            return "fake"

        def run(self, job, data, timeout=None):
            return SimpleNamespace(value=job.fallback(data), source="fallback", reason="mock", ms=1, raw="")

    monkeypatch.setattr(ec, "Clerk", FakeClerk)
    monkeypatch.setattr(ec, "manager", lambda args: None)
    out = tmp_path / "report.json"
    ec.run(SimpleNamespace(profile=False, timeout=1.0, hardware="", out=str(out), record=False, label=None))
    jobs = json.loads(out.read_text())["jobs"]
    for name in ("pick_mentions", "same_thing", "kind_of"):
        assert {"cases", "model_used", "correct", "fallback_correct", "median_ms"} <= jobs[name]["summary"].keys()
        assert jobs[name]["summary"]["correct"] == jobs[name]["summary"]["fallback_correct"]
    assert "correct" not in jobs["describe_mention"]["summary"] and jobs["describe_mention"]["summary"]["cases"] == 8
    assert "DESCRIBE_MENTION" in capsys.readouterr().out


def make_store(tmp_path):
    path = tmp_path / "fts_m.sqlite3"
    store = GraphStore(str(path))
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE chunk_map (id TEXT PRIMARY KEY, item_id TEXT, fts_rowid INTEGER, text TEXT)")
    for i in range(6):
        word = "BERT" if i < 4 else "ImageNet"
        conn.execute("INSERT INTO chunk_map VALUES (?, ?, 0, ?)", (f"c{i}", f"i{i}", f"Intro. We use {word} here. End."))
    conn.commit()
    conn.close()
    rng = np.random.default_rng(0)
    gids = {"method": store.new_group("method"), "dataset": store.new_group("dataset")}
    for i in range(6):
        kind, word = ("method", "BERT") if i < 4 else ("dataset", "ImageNet")
        store.replace_mentions(f"i{i}", [Mention(f"i{i}", kind, word.lower(), f"K{i}", word, f"c{i}", 11, 11 + len(word),
                                                  vector=rng.normal(size=4).astype(np.float32), group_id=gids[kind])])
    # one lone mention of another wording, so a control pair has somewhere to point
    store.replace_mentions("i9", [Mention("i9", "method", "gpt", "K9", "GPT", "c9", 0, 3, vector=np.ones(4, dtype=np.float32))])
    return path


def test_snapshot_sample_and_score_read_a_copy_without_a_model_or_chroma(tmp_path):
    make_store(tmp_path)
    args = SimpleNamespace(chroma_path=str(tmp_path), model="m", out=str(tmp_path / "a.json"))
    jt.snapshot(args)
    snap = json.loads((tmp_path / "a.json").read_text())
    assert len(snap) == 6 and "method:K0:bert" in snap and "method:K9:gpt" not in snap

    args = SimpleNamespace(chroma_path=str(tmp_path), model="m", per_stratum=5, seed=1, out=str(tmp_path / "p.csv"), key=str(tmp_path / "k.json"))
    jt.sample(args)
    rows = list(csv.DictReader(open(tmp_path / "p.csv", newline="")))
    key = json.loads((tmp_path / "k.json").read_text())
    assert [r["same"] for r in rows] == [""] * len(rows) and set(rows[0]) == {"pair_id", "kind", "passage_a", "passage_b", "same"}
    assert "merged" not in (tmp_path / "p.csv").read_text() and "[[" in rows[0]["passage_a"]
    assert sorted(v["merged"] for v in key.values()) == [False, True, True]  # dataset/2 has only one paper pair: merged, plus controls
    assert set(v["stratum"] for v in key.values()) == {"method/3-5", "dataset/2"}


def test_score_counts_judged_pairs_per_stratum(tmp_path, capsys):
    (tmp_path / "k.json").write_text(json.dumps({"p1": {"merged": True, "stratum": "method/2"}, "p2": {"merged": True, "stratum": "method/2"},
                                                   "p3": {"merged": False, "stratum": "method/2"}}))
    (tmp_path / "p.csv").write_text("pair_id,kind,passage_a,passage_b,same\np1,method,a,b,yes\np2,method,a,b,no\np3,method,a,b,\n")
    jt.score(SimpleNamespace(pairs=str(tmp_path / "p.csv"), key=str(tmp_path / "k.json")))
    assert "1/2 (50%)" in capsys.readouterr().out


def test_the_store_opens_read_only_and_a_key_that_does_not_match_stops_score(tmp_path):
    make_store(tmp_path)
    conn = jt.open_store(SimpleNamespace(chroma_path=str(tmp_path), model="m"))
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("CREATE TABLE nope (x)")
    (tmp_path / "k.json").write_text("{}")
    (tmp_path / "p.csv").write_text("pair_id,kind,passage_a,passage_b,same\np9,method,a,b,yes\n")
    with pytest.raises(SystemExit, match="p9"):
        jt.score(SimpleNamespace(pairs=str(tmp_path / "p.csv"), key=str(tmp_path / "k.json")))
