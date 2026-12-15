import os

import pytest

from backend.graph.corrections import Corrections
from backend.profile_manager import ProfileManager


@pytest.fixture
def profile_manager(monkeypatch, tmp_path):
    # the same three paths test_desk_state.py redirects
    monkeypatch.setattr(ProfileManager, "BASE_DIR", tmp_path)
    monkeypatch.setattr(ProfileManager, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(ProfileManager, "ACTIVE_PROFILE_FILE", tmp_path / "active_profile.json")
    return ProfileManager()


@pytest.fixture
def profile_id():
    return "default"


def memory():
    saved = {}
    return saved, Corrections(load=lambda: saved.get("state", {}), save=lambda s: saved.update(state=s) or True)


def test_not_connected_is_kept_listed_and_undone():
    saved, corrections = memory()
    row = corrections.add("not_connected", {"a_key": "BBBB2222", "b_key": "AAAA1111", "link": "similar"})
    assert corrections.hidden() == {("AAAA1111", "BBBB2222", "similar")}
    assert saved["state"]["version"] == 1 and saved["state"]["corrections"][0]["id"] == row["id"]
    assert [r["id"] for r in Corrections(load=lambda: saved["state"], save=lambda s: True).all()] == [row["id"]]
    assert corrections.undo(row["id"]) is True and corrections.hidden() == set()
    assert corrections.undo("nope") is False


def test_newest_correction_is_listed_first():
    _, corrections = memory()
    first = corrections.add("not_connected", {"a_key": "A", "b_key": "B", "link": "cites"})
    second = corrections.add("not_connected", {"a_key": "A", "b_key": "C", "link": "cites"})
    assert [r["id"] for r in corrections.all()] == [second["id"], first["id"]]


def test_an_unknown_kind_or_a_missing_field_is_refused():
    _, corrections = memory()
    with pytest.raises(ValueError):
        corrections.add("merge", {})
    with pytest.raises(ValueError):
        corrections.add("not_connected", {"a_key": "A"})


def test_an_unreadable_file_is_moved_aside_not_overwritten(profile_manager, profile_id):
    path = profile_manager.get_profile_graph_file(profile_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    assert profile_manager.load_graph_state(profile_id) == {"version": 1, "corrections": [], "maps": []}
    assert [f.read_text() for f in path.parent.glob("graph.json.*.bad")] == ["{not json"]  # was graph.json.bad


def test_a_second_unreadable_file_does_not_overwrite_the_first_copy(profile_manager, profile_id):
    path = profile_manager.get_profile_graph_file(profile_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    for text in ("{first", "{second"):
        path.write_text(text)
        profile_manager.load_graph_state(profile_id)
    assert sorted(f.read_text() for f in path.parent.glob("graph.json.*.bad")) == ["{first", "{second"]


def test_a_file_that_cannot_be_moved_aside_is_not_overwritten_by_a_save(profile_manager, profile_id, monkeypatch):
    path = profile_manager.get_profile_graph_file(profile_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    real = os.replace

    def replace(src, dst):  # only the move aside fails; the save's own atomic write would work
        if str(dst).endswith(".bad"):
            raise PermissionError("held by antivirus")
        real(src, dst)

    monkeypatch.setattr("os.replace", replace)
    corrections = Corrections(
        load=lambda: profile_manager.load_graph_state(profile_id),
        save=lambda s: profile_manager.save_graph_state(profile_id, s),
    )
    with pytest.raises(OSError):
        corrections.add("not_connected", {"a_key": "A", "b_key": "B", "link": "cites"})
    assert path.read_text() == "{not json"


def test_state_round_trips_through_the_profile_file_and_keeps_maps(profile_manager, profile_id):
    state = {"version": 1, "corrections": [], "maps": [{"id": "m"}]}
    assert profile_manager.save_graph_state(profile_id, state) is True
    assert profile_manager.load_graph_state(profile_id) == state


def test_a_failed_save_is_not_silent():
    corrections = Corrections(load=lambda: {}, save=lambda s: False)
    with pytest.raises(OSError):
        corrections.add("not_connected", {"a_key": "A", "b_key": "B", "link": "cites"})


def test_other_top_level_keys_survive_an_add(profile_manager, profile_id):
    profile_manager.save_graph_state(profile_id, {"version": 1, "corrections": [], "maps": [], "later": {"x": 1}})
    corrections = Corrections(
        load=lambda: profile_manager.load_graph_state(profile_id),
        save=lambda s: profile_manager.save_graph_state(profile_id, s),
    )
    corrections.add("not_connected", {"a_key": "A", "b_key": "B", "link": "cites"})
    assert profile_manager.load_graph_state(profile_id)["later"] == {"x": 1}


@pytest.mark.parametrize("bad", [1, ["a"], "", None])
def test_a_field_that_is_not_text_is_refused_and_nothing_is_stored(bad):
    saved, corrections = memory()
    with pytest.raises(ValueError):
        corrections.add("not_connected", {"a_key": bad, "b_key": "B", "link": "similar"})
    assert saved == {} and corrections.hidden() == set()


def test_only_the_kinds_fields_are_kept_and_id_and_at_are_generated():
    saved, corrections = memory()
    row = corrections.add("not_connected", {"a_key": "A", "b_key": "B", "link": "similar",
                                            "id": "mine", "at": "never", "junk": "x" * 100})
    assert set(row) == {"id", "kind", "at", "a_key", "b_key", "link"}
    assert row["id"] != "mine" and row["at"] != "never"
    assert saved["state"]["corrections"] == [row]


@pytest.mark.parametrize("bad_row", ["text", 7, None, {"kind": "not_connected"},
                                     {"kind": "not_connected", "a_key": "A", "b_key": 5, "link": "cites"},
                                     {"kind": "not_connected", "a_key": "", "b_key": "B", "link": "cites"}])
def test_one_bad_row_does_not_break_reading_the_good_ones(bad_row):
    good = {"id": "g", "kind": "not_connected", "a_key": "A", "b_key": "B", "link": "cites"}
    corrections = Corrections(load=lambda: {"corrections": [bad_row, good]}, save=lambda s: True)
    assert corrections.hidden() == {("A", "B", "cites")}
    assert good in corrections.all()
    assert corrections.undo("g") is True


@pytest.mark.parametrize("bad", ["oops", {"a": 1}, 3])
def test_corrections_that_are_not_a_list_count_as_empty(bad):
    saved = {}
    corrections = Corrections(load=lambda: {"corrections": bad}, save=lambda s: saved.update(state=s) or True)
    assert corrections.hidden() == set() and corrections.all() == []
    row = corrections.add("not_connected", {"a_key": "A", "b_key": "B", "link": "cites"})
    assert saved["state"]["corrections"] == [row]


def test_a_correction_keeps_the_paper_names_it_was_made_with():
    _, corrections = memory()
    corrections.add("not_connected", {"a_key": "A", "b_key": "B", "link": "similar",
                                      "a_label": "Lee (2020)", "b_label": "x" * 500, "anything_else": 1})
    row = corrections.all()[0]
    assert row["a_label"] == "Lee (2020)" and len(row["b_label"]) == 200 and "anything_else" not in row
    assert corrections.hidden() == {("A", "B", "similar")}


def test_an_empty_item_key_is_refused():
    _, corrections = memory()
    with pytest.raises(ValueError):
        corrections.add("not_connected", {"a_key": "", "b_key": "B", "link": "similar"})
