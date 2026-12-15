import math

import numpy as np

from backend.graph.things import cluster


def at(*degrees):
    return np.array([[math.cos(math.radians(d)), math.sin(math.radians(d))] for d in degrees])


def test_close_mentions_merge_and_far_ones_stay_apart():
    assert cluster(at(0, 10, 90), ["a", "b", "c"], threshold=0.82, band=0.06) == ([[0, 1], [2]], [])


def test_merges_never_chain_through_one_close_pair():
    # 0~1 and 1~2 are close, 0~2 is not: the average from {0, 1} to 2 is 0.75
    assert cluster(at(0, 25, 52), ["a", "b", "c"], threshold=0.82, band=0.06) == ([[0, 1], [2]], [])


def test_identical_wording_joins_whatever_the_vectors_say():
    assert cluster(at(0, 90), ["bert", "bert"])[0] == [[0, 1]]


def test_reader_links_win_over_vectors():
    groups, _ = cluster(at(0, 10, 90, 92), ["a", "b", "c", "c"], must=[(0, 2)], cannot=[(0, 1)])
    assert groups == [[0, 2, 3], [1]]


def test_a_cannot_link_keeps_even_identical_wording_apart():
    assert cluster(at(0, 0), ["bert", "bert"], cannot=[(0, 1)])[0] == [[0], [1]]


def test_wording_only_mentions_never_merge_by_vector():
    assert cluster(at(0, 1), ["foucault", "michel foucault"], exact=[True, True]) == ([[0], [1]], [])


def test_pairs_just_under_the_threshold_are_offered_for_review():
    groups, near = cluster(at(0, 38), ["a", "b"], threshold=0.82, band=0.06)
    assert groups == [[0], [1]] and [(i, j) for i, j, _ in near] == [(0, 1)] and 0.76 <= near[0][2] < 0.82


def test_a_wording_with_many_mentions_still_reaches_its_synonym():
    # 30 "bert" and 30 "bert model" at cross-similarity 0.936: neighbours must come from outside a mention's own wording group
    angles = [0] * 30 + [20.5] * 30
    groups, _ = cluster(at(*angles), ["bert"] * 30 + ["bert model"] * 30, threshold=0.82, band=0.06)
    assert groups == [list(range(60))]


def test_a_cannot_link_still_holds_across_many_mentions():
    angles = [0] * 20 + [10] * 20
    groups, _ = cluster(at(*angles), ["bert"] * 20 + ["bert model"] * 20, cannot=[(0, 20)])
    assert groups == [list(range(20)), list(range(20, 40))]
