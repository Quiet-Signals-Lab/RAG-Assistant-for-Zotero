import pytest

from backend.graph.store import GraphStore, Work
from backend.graph.works import MAX_CITERS, _pieces, compact, find_works, shared_works
from backend.vector_db import ChromaClient

LSTM = ("Hochreiter", "Long short-term memory for sequences", 1997)
GAN = ("Goodfellow", "Generative adversarial nets and their uses", 2014)
BERT = ("Devlin", "Pre-training of deep bidirectional transformers", 2019)


def entry(n, work, venue="In Proceedings of the Annual Meeting, pages 1-9"):
    who, title, year = work
    return f"[{n}] A. Someone and B. {who}. {title}. {venue}, {year}."


def references(*works):
    return " ".join(entry(n, w) for n, w in enumerate(works, 1))


def titles(text):
    return [p for p, _, _ in _pieces(text)]


def test_a_reference_list_is_cut_at_sentence_ends_quotes_and_years():
    assert titles(entry(1, LSTM)) == ["Long short-term memory for sequences"]
    assert titles('[2] B. Hochreiter, "Long short-term memory for sequences," in Proc. ACL, 1997.') \
        == ["Long short-term memory for sequences"]
    assert titles("Hochreiter et al. (1997). Long short-term memory for sequences.") \
        == ["Long short-term memory for sequences"]


def test_a_piece_knows_the_word_before_it_and_the_year_beside_it():
    assert list(_pieces(entry(1, LSTM))) == [("Long short-term memory for sequences", "hochreiter", "1997")]
    # the year before the title, as in author-date lists
    assert list(_pieces("Hochreiter, S. (1997). Long short-term memory for sequences. Neural Computation."))[0][1:] \
        == ("hochreiter", "1997")


@pytest.mark.parametrize("line", [
    "In Proceedings of the Annual Meeting of the Association",  # venue
    "Cambridge University Press",  # publisher
    "Marco Barreno, Blaine Nelson, and Anthony Joseph",  # a run of names
    "Sepp Hochreiter and Juergen Schmidhuber",
    "Addis Ababa, Ethiopia, April 26-30",
    "arXiv preprint arXiv:2305.10403",
    "Neural networks",  # two words
])
def test_publisher_venue_name_and_short_lines_are_not_titles(line):
    assert titles(f"Smith, J. {line}. Smith, J. {line}.") == []


def test_a_title_case_title_without_a_comma_is_kept_and_with_commas_is_read_as_names():
    assert titles("A. Smith. Attention Is All You Need. B. Jones.") == ["Attention Is All You Need"]
    assert titles("A. Smith. Deep, Wide, And Cheap Models. B. Jones.") == []


def test_a_piece_recurring_with_the_same_author_and_year_is_a_work():
    refs = {"1": references(LSTM, GAN), "2": references(GAN, LSTM), "3": references(BERT)}
    works = {w.title: w for w in find_works(refs, {})}
    assert set(works) == {LSTM[1], GAN[1]}
    assert works[LSTM[1]].item_ids == ["1", "2"] and works[LSTM[1]].owned == ""


def test_a_piece_whose_papers_disagree_on_the_author_or_year_is_not_a_work():
    other_author = ("Schmidhuber", LSTM[1], 1997)
    other_year = ("Hochreiter", LSTM[1], 1998)
    assert find_works({"1": references(LSTM), "2": references(other_author)}, {}) == []
    assert find_works({"1": references(LSTM), "2": references(other_year)}, {}) == []
    # three of four agreeing is above 0.7; two of three is not
    four = {str(i): references(LSTM) for i in range(3)} | {"3": references(other_year)}
    assert [w.item_ids for w in find_works(four, {})] == [["0", "1", "2", "3"]]
    three = {"0": references(LSTM), "1": references(LSTM), "2": references(other_year)}
    assert find_works(three, {}) == []


def test_pieces_are_compared_with_spaces_and_hyphens_removed():
    assert compact("Learning regular lan- guages") == compact("Learning regular languages") == "learningregularlanguages"
    broken = ("Hochreiter", "Long short-term mem- ory for sequences", 1997)
    works = find_works({"1": references(LSTM), "2": references(broken)}, {})
    assert len(works) == 1 and works[0].item_ids == ["1", "2"]


def test_a_work_with_a_library_papers_title_is_marked_owned():
    refs = {"1": references(LSTM), "2": references(LSTM)}
    assert find_works(refs, {"9": "Long Short-Term Memory for Sequences", "8": "Other"})[0].owned == "9"


@pytest.fixture
def store(tmp_path):
    return GraphStore(ChromaClient(db_path=str(tmp_path), embedding_model_id="test-model").fts_path)


def store_works(store, cited):
    """cited: title -> item ids."""
    store.replace_works([Work(compact(t), t, "", ids) for t, ids in cited.items()])


def test_two_papers_are_connected_by_two_or_more_shared_works_with_their_titles(store):
    store_works(store, {"A work": ["1", "2", "3"], "Another work": ["1", "2"], "Third work": ["1", "3"]})
    assert shared_works(store, "1") == {"2": ["A work", "Another work"], "3": ["A work", "Third work"]}
    assert shared_works(store, "2") == {"1": ["A work", "Another work"]}  # one shared work with 3 is not enough
    assert shared_works(store, "9") == {}


def test_a_work_cited_by_more_than_thirty_papers_does_not_count(store):
    crowd = [str(i) for i in range(MAX_CITERS + 1)]
    store_works(store, {"Cited by everyone": crowd, "Cited by few": ["0", "1"]})
    assert shared_works(store, "0") == {}  # one of the two shared works is a hub
    store_works(store, {"Cited by everyone": crowd[:MAX_CITERS], "Cited by few": ["0", "1"]})
    assert shared_works(store, "0") == {"1": ["Cited by everyone", "Cited by few"]}


def test_dropping_a_paper_drops_its_works(store):
    from backend.graph.store import delete_item_rows
    store_works(store, {"A work": ["1", "2"], "Another work": ["1", "2"]})
    with store._conn() as conn:
        delete_item_rows(conn, "2")
    assert shared_works(store, "1") == {}
