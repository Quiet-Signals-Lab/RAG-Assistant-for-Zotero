import pytest

from backend.spelling import american, variants


@pytest.mark.parametrize("query, expected", [
    ("LLM de-anonymisation", ["de-anonymization", "deanonymisation", "deanonymization"]),
    ("LLM deanonymization", ["deanonymisation"]),
    ("Tokenisation and normalising flows", ["tokenization", "normalizing"]),
    ("analysing behavioural data", ["analyzing", "behavioral"]),
    ("color centers in neighbouring labs", ["colour", "centres", "neighboring"]),
    ("pre-training and fine-tuning", ["pretraining", "finetuning"]),
    ("re-identification", ["reidentification"]),
    ("modelling", ["modeling"]),
])
def test_other_spellings(query, expected):
    assert variants(query) == expected


@pytest.mark.parametrize("query", [
    "precise unsupervised exercise otherwise pairwise", "improvisation and revised premises", "resize the laboratory",
    "collaborative programming", "riders since 2015", "state-of-the-art zero-shot", "",
])
def test_words_with_one_spelling_are_left_alone(query):
    assert variants(query) == []


def test_a_form_already_in_the_query_is_not_repeated():
    assert variants("anonymisation anonymization") == []


def test_american_keeps_everything_but_british_spellings():
    assert american("What does Staab say on LLM de-anonymisation and behavioural modelling?") == \
        "What does Staab say on LLM de-anonymization and behavioral modeling?"
    assert american("Color centers, organised precisely") == "Color centers, organized precisely"
