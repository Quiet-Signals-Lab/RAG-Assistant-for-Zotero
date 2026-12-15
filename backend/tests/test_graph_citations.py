from backend.graph.citations import CatalogueEntry, Citation, citing_passage, find_citations, norm, norm_with_map

REFS = (
    "[11] S. Hochreiter and J. Schmidhuber. Long short-term memory. Neural computation, 9(8):1735-1780, 1997. "
    "[12] G. Da San Martino, S. Yu, A. Barron-Cedeno, R. Petrov, and P. Nakov. Fine-grained analysis of propa- "
    "ganda in news articles. In Proceedings of EMNLP, 2019. "
    "[13] Y. LeCun, Y. Bengio, and G. Hinton. Deep learning. Nature, 521, 2015. doi:10.1038/NATURE14539"
)
CATALOGUE = [
    CatalogueEntry("1", "Long Short-Term Memory", "", "Hochreiter", 1997),
    CatalogueEntry("2", "Fine-Grained Analysis of Propaganda in News Articles", "", "Da San Martino", 2019),
    CatalogueEntry("3", "Deep learning", "10.1038/nature14539", "LeCun", 2015),
    CatalogueEntry("4", "Deep learning", "", "Goodfellow", 2016),
    CatalogueEntry("5", "Attention Is All You Need", "", "Vaswani", 2017),
    CatalogueEntry("6", "Introduction", "", "", None),
]
PASSAGES = [
    ("7:0", "Recurrent models such as LSTMs [11] remain strong baselines."),
    ("7:1", "We follow Da San Martino et al. (2019) and annotate at the fragment level."),
    ("7:2", "Nothing relevant here."),
]


def test_norm_lowercases_strips_punctuation_and_joins_line_break_hyphens():
    assert norm("Fine-Grained  Analysis of Propa- ganda!") == "fine grained analysis of propaganda"


def test_norm_with_map_points_back_into_the_original():
    text = "A. Smith.  Long Short-Term"
    normalised, starts = norm_with_map(text)
    i = normalised.index("long")
    assert text[starts[i]:starts[i] + 4] == "Long"
    assert len(starts) == len(normalised)


def test_finds_long_titles_short_titles_with_backup_and_dois():
    found = {c.cited: c for c in find_citations(REFS, CATALOGUE, own_id="99")}
    assert list(found) == ["1", "2", "3"]
    assert found["1"].number == 11 and "Hochreiter" in found["1"].entry
    assert found["2"].number == 12 and found["3"].number == 13


def test_a_short_title_alone_is_not_a_citation():
    text = "Introduction. We use deep learning methods throughout, as in 2015 and 2016."
    assert find_citations(text, CATALOGUE, own_id="99") == []


def test_a_title_inside_a_longer_word_run_must_match_whole_words():
    text = "J. Doe. Long short-term memorys and friends. 1997."
    assert find_citations(text, CATALOGUE[:1], own_id="99") == []


def test_an_item_never_cites_itself():
    assert [c.cited for c in find_citations(REFS, CATALOGUE, own_id="1")] == ["2", "3"]


def test_citing_passage_by_number_then_by_author_and_year():
    found = {c.cited: c for c in find_citations(REFS, CATALOGUE, own_id="7")}
    assert citing_passage(found["1"], CATALOGUE[0], PASSAGES) == "7:0"
    assert citing_passage(found["2"], CATALOGUE[1], PASSAGES) == "7:1"
    assert citing_passage(found["3"], CATALOGUE[2], PASSAGES) == ""


def test_a_short_surname_must_match_whole_words():
    he = CatalogueEntry("1", "Deep learning", "", "He", 2015)
    text = "The deep learning boom. See Smith, 2015 for details."
    assert find_citations(text, [he], own_id="99") == []
    assert [c.cited for c in find_citations("K. He. Deep learning. 2015.", [he], own_id="99")] == ["1"]


def test_citing_passage_short_surname_must_match_whole_words():
    he = CatalogueEntry("1", "Deep learning", "", "He", 2015)
    citation = Citation("1", "", None)
    assert citing_passage(citation, he, [("p:0", "The boom of 2015 was large."), ("p:1", "As He et al. (2015) show.")]) == "p:1"
    assert citing_passage(citation, he, [("p:0", "The boom of 2015 was large.")]) == ""


def test_a_short_surname_cut_by_the_window_edge_does_not_match():
    he = CatalogueEntry("1", "Deep learning", "", "He", 2015)
    text = "the " + "a " * 122 + "ab " + "Deep learning 2015."
    assert find_citations(text, [he], own_id="99") == []


def test_a_year_inside_a_longer_number_does_not_match():
    he = CatalogueEntry("1", "Deep learning", "", "He", 2015)
    assert find_citations("K. He. Deep learning. 120150.", [he], own_id="99") == []


def test_a_doi_does_not_match_inside_a_longer_doi():
    short = CatalogueEntry("8", "Chapter", "10.1007/978-3-030-58452-8_1", "", None)
    assert find_citations("[1] Other. doi:10.1007/978-3-030-58452-8_13", [short], own_id="99") == []
    assert find_citations("[1] Other. doi:10.1007/978-3-030-58452-8_1.", [short], own_id="99")[0].cited == "8"
    assert find_citations("[1] Other. doi:10.1007/978-3-030-58452-8_1", [short], own_id="99")[0].cited == "8"
    assert find_citations("[1] Other. doi:10.1007/978-3-030-58452-8_1.2", [short], own_id="99") == []
