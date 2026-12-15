import numpy as np

from backend.graph.similar import best_pairs, mean_vector


def test_mean_vector_is_unit_length():
    assert np.allclose(mean_vector(np.array([[1.0, 0.0], [0.0, 1.0]])), [0.7071, 0.7071], atol=1e-3)


def test_best_pairs_uses_each_passage_once_and_stops_at_the_threshold():
    a = np.array([[1.0, 0.0], [0.0, 1.0], [0.7, 0.7]])
    b = np.array([[1.0, 0.0], [0.1, 1.0]])
    pairs = best_pairs(["a:0", "a:1", "a:2"], a, ["b:0", "b:1"], b, keep=3, threshold=0.6)
    assert [(x, y) for x, y, _ in pairs] == [("a:0", "b:0"), ("a:1", "b:1")]
    assert pairs[0][2] > pairs[1][2] > 0.99
    assert best_pairs(["a:0"], a[:1], ["b:1"], b[1:], keep=3, threshold=0.6) == []
    assert best_pairs([], np.empty((0, 0)), ["b:0"], b[:1]) == []
