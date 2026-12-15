from backend.citation_repair import repair

LIPTON = {"id": 1, "authors": "Lipton", "year": 2018}
WEN = {"id": 2, "authors": "Wen & Li", "year": "2020"}
LERMEN = {"id": 3, "authors": "Lermen et al.", "year": 2023}
MULLER = {"id": 4, "authors": "Müller", "year": 2021}
ZHANG = {"id": 5, "authors": "张", "year": 2019}
SOURCES = [LIPTON, WEN, LERMEN, MULLER, ZHANG]


def test_a_narrative_mention_gets_its_number_and_keeps_its_wording():
    assert repair("Lipton (2018) argues that it is vague.", SOURCES) == "Lipton (2018) [1] argues that it is vague."


def test_et_al_and_two_author_forms_in_both_styles():
    assert repair("Lermen et al. (2023) show it.", SOURCES) == "Lermen et al. (2023) [3] show it."
    assert repair("Wen and Li (2020) disagree.", SOURCES) == "Wen and Li (2020) [2] disagree."
    assert repair("It holds (Lermen et al., 2023).", SOURCES) == "It holds (Lermen et al., 2023) [3]."
    assert repair("It holds (Wen & Li, 2020).", SOURCES) == "It holds (Wen & Li, 2020) [2]."
    assert repair("It holds (Lipton, 2018).", SOURCES) == "It holds (Lipton, 2018) [1]."


def test_a_parenthetical_of_two_works_gets_both_numbers_after_the_closing_bracket():
    assert repair("Both agree (Lipton, 2018; Müller, 2021).", SOURCES) == "Both agree (Lipton, 2018; Müller, 2021) [1][4]."
    # a work that matches nothing is skipped, the other still numbered
    assert repair("Both agree (Smith, 2019; Lipton, 2018).", SOURCES) == "Both agree (Smith, 2019; Lipton, 2018) [1]."


def test_surnames_match_without_case_or_accents_and_a_year_letter_is_ignored():
    assert repair("MULLER (2021) and Zhang's work.", SOURCES) == "MULLER (2021) [4] and Zhang's work."
    assert repair("Lipton (2018a) argues it.", SOURCES) == "Lipton (2018a) [1] argues it."
    assert repair("Mueller (2021) is not Müller.", SOURCES) == "Mueller (2021) is not Müller."  # transliteration is not matching


def test_a_non_latin_surname():
    assert repair("张 (2019) 认为这是对的。", SOURCES) == "张 (2019) [5] 认为这是对的。"


def test_a_name_with_a_particle():
    sources = [{"id": 7, "authors": "van der Berg", "year": 2022}]
    assert repair("van der Berg (2022) finds it.", sources) == "van der Berg (2022) [7] finds it."


def test_a_mention_that_already_has_its_number_in_the_sentence_is_left_alone():
    for text in ("Lipton (2018) argues it [1].", "As argued [1], Lipton (2018) is clear.", "Lipton (2018) argues it [1, 3]."):
        assert repair(text, SOURCES) == text
    # another sentence's number does not count
    assert repair("It is vague [1]. Lipton (2018) says so.", SOURCES) == "It is vague [1]. Lipton (2018) [1] says so."
    # "et al." does not end the sentence
    assert repair("Lermen et al. (2023) show it [3].", SOURCES) == "Lermen et al. (2023) show it [3]."


def test_two_mentions_of_one_source_in_a_sentence_are_numbered_once():
    assert repair("Lipton (2018) and later (Lipton, 2018) agree.", SOURCES) == "Lipton (2018) [1] and later (Lipton, 2018) agree."


def test_ambiguity_means_no_change():
    twins = [{"id": 1, "authors": "Smith", "year": 2019}, {"id": 2, "authors": "Smith & Jones", "year": 2019}]
    for text in ("Smith (2019) argues it.", "It holds (Smith, 2019)."):
        assert repair(text, twins) == text
    # surname matches, year does not
    assert repair("Lipton (2017) argues it.", SOURCES) == "Lipton (2017) argues it."
    # the second author is not the first surname
    assert repair("Li and Wen (2020) argue it.", SOURCES) == "Li and Wen (2020) argue it."


def test_unknown_numbers_go_and_known_ones_stay():
    assert repair("It is vague [9].", SOURCES) == "It is vague."
    assert repair("It is vague [1, 9].", SOURCES) == "It is vague [1]."
    assert repair("It is vague [1, 9, 3].", SOURCES) == "It is vague [1, 3]."
    assert repair("It is vague [1][9] and clear [9][3].", SOURCES) == "It is vague [1] and clear [3]."
    assert repair("[9] It is vague.", SOURCES) == "It is vague."
    assert repair("It is vague [9, 10]\nNext line.", SOURCES) == "It is vague\nNext line."


def test_a_number_from_an_earlier_turn_that_is_in_the_sources_stays():
    assert repair("As before [2].", [WEN]) == "As before [2]."


def test_fenced_and_inline_code_is_left_alone():
    text = "Lipton (2018) says:\n```\nx = a[9]\nLipton (2018)\n```\nand `b[8]` too [9]."
    assert repair(text, SOURCES) == "Lipton (2018) [1] says:\n```\nx = a[9]\nLipton (2018)\n```\nand `b[8]` too."
    assert repair("```\nunclosed [9]", SOURCES) == "```\nunclosed [9]"


def test_nothing_else_changes():
    text = "# Heading\n\n- first point [1]\n- second  point with  spaces\n\n  Indented (2018)."
    assert repair(text, SOURCES) == text
    assert repair("", SOURCES) == ""


def test_an_interval_or_a_year_in_brackets_is_not_a_citation():
    sources = [{"id": 1, "authors": "Lipton", "year": 2018}]
    text = "Scores are scaled to [0, 1] and the [2018] survey is cited [1]."
    assert repair(text, sources) == text


def test_a_source_listed_twice_is_still_one_source():
    source = {"id": 1, "authors": "Lipton", "year": 2018}
    assert repair("Lipton (2018) disagrees.", [source, dict(source)]) == "Lipton (2018) [1] disagrees."


def test_a_sentence_that_points_back_takes_the_marks_of_the_sentence_before_it():
    assert repair("X holds [1][2]. They disagree on Y.", SOURCES) == "X holds [1][2]. They disagree on Y [1][2]."


def test_the_marks_carry_on_through_a_chain_of_pointing_back_sentences():
    text = "[2] notes that X is hard. The paper also highlights recall. It adds precision as well."
    assert repair(text, SOURCES) == "[2] notes that X is hard. The paper also highlights recall [2]. It adds precision as well [2]."


def test_a_sentence_that_does_not_point_back_takes_no_marks():
    assert repair("X holds [1]. However, Y is open.", SOURCES) == "X holds [1]. However, Y is open."


def test_a_new_paragraph_does_not_inherit_marks():
    assert repair("X holds [1].\n\nIt also matters elsewhere today.", SOURCES) == "X holds [1].\n\nIt also matters elsewhere today."


def test_an_opener_must_be_a_whole_word():
    assert repair("X holds [1]. Italy is a country in Europe.", SOURCES) == "X holds [1]. Italy is a country in Europe."


def test_a_sentence_shorter_than_four_words_takes_no_marks():
    assert repair("X holds [1]. It is so.", SOURCES) == "X holds [1]. It is so."


def test_a_sentence_that_already_has_a_mark_is_not_changed():
    assert repair("X holds [1]. This shows Y [2].", SOURCES) == "X holds [1]. This shows Y [2]."


def test_an_uncited_sentence_gives_nothing_to_the_next():
    assert repair("Nothing is cited here. It goes on without one.", SOURCES) == "Nothing is cited here. It goes on without one."


def test_a_question_is_not_a_pointing_back_opener():
    assert repair("X holds [1]. Is this also true elsewhere?", SOURCES) == "X holds [1]. Is this also true elsewhere?"


def test_the_marks_go_before_a_question_mark():
    assert repair("X holds [1]. They then ask whether Y holds?", SOURCES) == "X holds [1]. They then ask whether Y holds [1]?"


def test_an_author_year_sentence_passes_its_mark_to_the_follow_on():
    assert repair("Lipton (2018) argues recall. He also argues Y.", SOURCES) == "Lipton (2018) [1] argues recall. He also argues Y [1]."
