"""Similar passages: a paper's mean vector, and the best matching passages between two papers."""

from typing import List, Tuple

import numpy as np

# shortcut: fixed starting values, set them from scripts/measure_graph.py and the spec's time target
NEIGHBOURS = 10
KEEP_PAIRS = 3
THRESHOLD = 0.6


def _unit(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.where(norms == 0, 1.0, norms)


def mean_vector(vectors: np.ndarray) -> np.ndarray:
    return _unit(np.asarray(vectors, dtype=float).mean(axis=0))


def best_pairs(a_ids: List[str], a_vectors: np.ndarray, b_ids: List[str], b_vectors: np.ndarray,
               keep: int = KEEP_PAIRS, threshold: float = THRESHOLD) -> List[Tuple[str, str, float]]:
    """Highest-cosine pairs, each passage used at most once, stopping below `threshold`."""
    if not len(a_ids) or not len(b_ids):
        return []
    sims = _unit(np.asarray(a_vectors, dtype=float)) @ _unit(np.asarray(b_vectors, dtype=float)).T
    pairs = []
    while len(pairs) < keep:
        i, j = np.unravel_index(np.argmax(sims), sims.shape)
        if sims[i, j] < threshold:
            break
        pairs.append((a_ids[i], b_ids[j], float(sims[i, j])))
        sims[i, :] = -np.inf
        sims[:, j] = -np.inf
    return pairs
