import pytest

from backend.refer import by_year, date_order, resolve

RUDIN = {"id": 1, "authors": "Rudin", "year": 2018, "title": "Stop explaining black box machine learning models"}
GUIDOTTI = {"id": 2, "authors": "Guidotti et al.", "year": 2018, "title": "A survey of methods for explaining black box models"}
LIPTON = {"id": 3, "authors": "Lipton", "year": 2017, "title": "The mythos of model interpretability"}
LUNDBERG = {"id": 4, "authors": "Lundberg & Lee", "year": 2017, "title": "A unified approach to interpreting model predictions"}
LIPTON_RNN = {"id": 5, "authors": "Lipton", "year": 2015, "title": "A critical review of recurrent neural networks"}
LAST = [RUDIN, GUIDOTTI, LIPTON]
ALL = LAST + [LUNDBERG, LIPTON_RNN]


@pytest.mark.parametrize("message, expected", [
    ("what does [2] say", [2]),
    ("[2] and [4]", [2, 4]),
    ("what does [4] say about that", [4]),
    ("[9] and [1]", [1]),
])
def test_a_bracketed_number_that_is_a_source_id_names_that_source(message, expected):
    assert resolve(message, LAST, ALL) == expected


def test_a_bracketed_number_that_is_no_source_id_names_nothing():
    assert resolve("what about [9]", LAST, ALL) is None


@pytest.mark.parametrize("message, expected", [
    ("ok summarise the last one for me", [3]),
    ("compare the first and the third on data used", [1, 3]),
    ("is the second one about bars or events?", [2]),
    ("do the first two papers reach the same conclusion?", [1, 2]),
    ("the 2nd one", [2]),
    ("the latter", [3]),
    ("the former", [1]),
    ("the first three", [1, 2, 3]),
    ("the last two", [2, 3]),
    ("the last paper", [3]),
])
def test_an_ordinal_names_its_position_in_the_last_answer(message, expected):
    assert resolve(message, LAST, ALL) == expected


@pytest.mark.parametrize("message", ["what is the first step of the method?", "the first time I asked"])
def test_an_ordinal_followed_by_other_words_names_nothing(message):
    assert resolve(message, LAST, ALL) is None


@pytest.mark.parametrize("message, last", [
    ("the fifth one", LAST),
    ("the first two", [RUDIN]),
    ("the first one", []),
])
def test_an_ordinal_beyond_the_last_answer_or_with_no_last_answer_names_nothing(message, last):
    assert resolve(message, last, ALL) is None


@pytest.mark.parametrize("message, expected", [
    ("what does Lundberg say", [4]),
    ("Guidotti et al. say so", [2]),
    ("is Lundberg and Lee right?", [4]),
    ("compare Rudin and Guidotti", [1, 2]),
    ("Lipton's view on that", None),
])
def test_a_surname_names_the_source_it_is_the_first_author_of(message, expected):
    assert resolve(message, LAST, ALL) == expected


def test_a_surname_shared_by_two_sources_is_ambiguous():
    assert resolve("and who wrote Lipton's one?", LAST, ALL) is None
    assert resolve("what does compare Lipton say", LAST, ALL) is None


def test_a_capitalised_first_word_of_a_sentence_is_not_a_surname():
    assert resolve("Lundberg shows it", LAST, ALL) is None


@pytest.mark.parametrize("message, expected", [
    ("tell me more about the survey", [2]),
    ("the mythos paper", [3]),
    ("the recurrent one", [5]),
])
def test_a_title_word_names_the_source_whose_title_has_it(message, expected):
    assert resolve(message, LAST, ALL) == expected


def test_a_title_word_in_two_titles_names_nothing():
    assert resolve("the models paper", LAST, ALL) is None


def test_a_stop_word_before_one_is_not_a_title_word():
    assert resolve("the same paper", LAST, ALL) is None


@pytest.mark.parametrize("message, expected", [
    ("which of these has a benchmark?", [1, 2, 3]),
    ("which of them was published first", [1, 2, 3]),
    ("do both of them agree?", [1, 2, 3]),
    ("which one is clearer", [1, 2, 3]),
    ("between them, which is shorter?", [1, 2, 3]),
])
def test_a_group_word_names_every_source_of_the_last_answer(message, expected):
    assert resolve(message, LAST, ALL) == expected


def test_a_group_word_with_no_last_answer_names_nothing():
    assert resolve("which of these has a benchmark?", [], ALL) is None


@pytest.mark.parametrize("message", ["how does dropout work?", "what is it for?"])
def test_a_message_with_no_pointer_names_nothing(message):
    assert resolve(message, LAST, ALL) is None


@pytest.mark.parametrize("message, expected", [
    ("which of them was published first", "oldest"),
    ("Which of the papers you found is the most recent?", "newest"),
    ("which is older", "oldest"),
])
def test_date_order_asks_for_the_oldest_or_newest(message, expected):
    assert date_order(message) == expected


@pytest.mark.parametrize("message", [
    "is the newest one also the one with the largest dataset, and how do they compare",
    "how does it work",
    "the newest and the oldest",
])
def test_date_order_is_none_for_long_messages_no_order_or_both(message):
    assert date_order(message) is None


@pytest.mark.parametrize("message, expected", [
    ("which of them was published first", "oldest"),
    ("Which of the papers you found is the most recent?", "newest"),
    ("Which of these is the earliest, and what does it argue?", None),
    ("which is newer, the first or the second?", None),
])
def test_date_order_leaves_a_message_with_a_second_request_to_the_model(message, expected):
    assert date_order(message) == expected


PARISOTTO = {"id": 9, "authors": "Parisotto", "year": 2016}
KIM = {"id": 6, "authors": "Kim", "year": 2017}
SMITH = {"id": 4, "authors": "Smith", "year": None}
JONES = {"id": 5, "authors": "Jones", "year": None}
LIPTON_2021 = {"id": 3, "authors": "Lipton", "year": 2021}
LIPTON_2018 = {"id": 3, "authors": "Lipton", "year": 2018}
WEN_2018 = {"id": 7, "authors": "Wen & Li", "year": "2018-05"}


@pytest.mark.parametrize("sources, which, expected", [
    ([KIM, PARISOTTO], "oldest", "By year, the oldest is [9] Parisotto (2016), then [6] Kim (2017)."),
    ([KIM, PARISOTTO], "newest", "By year, the newest is [6] Kim (2017), then [9] Parisotto (2016)."),
    ([KIM, WEN_2018], "oldest", "By year, the oldest is [6] Kim (2017), then [7] Wen & Li (2018)."),
    ([RUDIN, GUIDOTTI, LIPTON_2021], "oldest",
     "By year, the oldest are [1] Rudin (2018) and [2] Guidotti et al. (2018), both from 2018, then [3] Lipton (2021)."),
    ([RUDIN, GUIDOTTI], "oldest", "[1] Rudin (2018) and [2] Guidotti et al. (2018) are both from 2018."),
    ([RUDIN, GUIDOTTI, LIPTON_2018], "newest",
     "[1] Rudin (2018), [2] Guidotti et al. (2018) and [3] Lipton (2018) are all from 2018."),
    ([PARISOTTO, KIM, SMITH], "oldest",
     "By year, the oldest is [9] Parisotto (2016), then [6] Kim (2017). I have no year for [4] Smith."),
    ([SMITH, JONES], "newest", "I do not have the years to order these: [4] Smith and [5] Jones."),
])
def test_by_year_states_the_order_from_the_years(sources, which, expected):
    assert by_year(sources, which) == expected
