"""The roles a passage plays in its paper (backend/roles.py): by heading and by sentence."""

import pytest

from backend.roles import ROLES, roles_of


@pytest.mark.parametrize("section, role", [
    ("Limitations", "limitation"),
    ("6.2 Threats to validity", "limitation"),
    ("6 Weaknesses", "limitation"),
    ("Future Work", "open"),
    ("Open problems", "open"),
    ("1.1 Our contributions", "contribution"),
    ("3 Methods", "method"),
    ("Datasets", "data"),
    ("5 Results", "finding"),
])
def test_a_heading_gives_a_role(section, role):
    assert role in roles_of("Some text without any cue in it.", section)


def test_a_heading_can_name_two_roles():
    assert roles_of("Text.", "Limitations and future work") == {"limitation", "open"}


@pytest.mark.parametrize("role, text", [
    ("definition", "We define a de-anonymisation attack as any attempt to link a text to its author."),
    ("definition", "Perplexity refers to how surprised a model is by held-out text."),
    ("definition", "Here, by fairness we mean equal error rates across groups."),
    ("definition", "Memorisation is defined as the verbatim reproduction of training text."),
    ("assumption", "We assume that the attacker has access to the author's earlier posts."),
    ("assumption", "Assuming that the samples are independent, the bound holds."),
    ("assumption", "Our assumption is a closed set of candidate authors."),
    ("assumption", "The method presupposes a labelled reference corpus."),
    ("contribution", "We propose a method that links posts without any labels."),
    ("contribution", "In this paper, we show that the attack works at scale."),
    ("contribution", "Our main contributions are threefold."),
    ("contribution", "This paper presents a benchmark of 12 tasks."),
    ("limitation", "A limitation of our approach is its reliance on long texts."),
    ("limitation", "Our approach cannot handle code-mixed posts."),
    ("limitation", "We do not evaluate on languages other than English."),
    ("limitation", "This study is limited to one platform."),
    ("open", "How to defend against this remains an open question."),
    ("open", "We leave the extension to images for future work."),
    ("open", "Further research is needed on multilingual settings."),
    ("open", "The role of context length is still unresolved."),
])
def test_a_sentence_gives_a_role(role, text):
    assert role in roles_of(text, "")


def test_limitations_of_prior_work_are_not_the_papers_own():
    related = "Prior work has important limitations: earlier methods cannot scale, and previous approaches are limited to short texts."
    assert "limitation" not in roles_of(related, "2 Related work")


def test_a_pointer_to_an_appendix_or_table_is_not_a_definition():
    assert "definition" not in roles_of("Refer to Appendix B for the privacy rules, and to Table 3 for the counts.", "")
    assert "definition" not in roles_of("For the full list, the reader refers to Section 4.", "")


def test_a_plain_passage_has_no_role():
    assert roles_of("The posts were collected between 2019 and 2021 and then cleaned.", "") == set()
    assert roles_of("", "") == set()


def test_every_role_it_gives_is_listed():
    assert ROLES == ("definition", "assumption", "contribution", "limitation", "open", "method", "data", "finding")
