"""Time the Connections build (backend/graph/): reading vectors back from Chroma, finding
neighbouring items, building one item's links, and a whole run.

    # Synthetic index in a temporary folder (deleted on exit); touches no profile or Zotero data
    .venv/bin/python scripts/measure_graph.py --items 200 --passages 40 --dim 384

    # Your own index: only the two read timings. Pass a COPY of the index folder.
    .venv/bin/python scripts/measure_graph.py --chroma-path /copy/of/chroma --model bge-base

Opening an index is not read-only (ChromaClient and GraphStore create tables in it), so never
point --chroma-path at a live profile folder.
"""

import argparse
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.graph.builder import GraphBuilder  # noqa: E402
from backend.graph.store import GraphStore  # noqa: E402
from backend.vector_db import ChromaClient  # noqa: E402

SAMPLE = 50
TOPICS = 10
CITES_PER_ITEM = 5
WORDS = ["adaptive", "bayesian", "causal", "dynamic", "empirical", "federated", "graphical", "hybrid",
         "iterative", "joint", "kernel", "latent", "modular", "neural", "optimal", "probabilistic"]


class FakeZotero:
    """Stands in for ZoteroLibrary, which a synthetic run does not have."""

    def __init__(self, surnames):
        self.surnames = surnames

    def get_related_items(self):
        return {}

    def get_bibliographic(self, ids):
        return {i: {"item_key": f"K{i}", "group_id": None, "doi": "",
                    "creators": [{"first": "Ann", "last": self.surnames[i], "role": "author"}]} for i in ids}


def title(n: int) -> str:
    return f"Notes on {WORDS[n % 16]} {WORDS[(n // 16) % 16]} methods number {n}"


def unit(v):
    return v / np.linalg.norm(v)


def build_synthetic(chroma, store, items: int, passages: int, dim: int):
    """Vectors share a topic direction plus noise, so some passage pairs pass the 0.6 threshold."""
    rng = np.random.default_rng(0)
    py = random.Random(0)
    topics = [unit(rng.normal(size=dim)) for _ in range(TOPICS)]
    surnames = {str(n): f"Writer{n}" for n in range(items)}
    for n in range(items):
        item_id = str(n)
        vectors = [unit(topics[n % TOPICS] + 0.6 * unit(rng.normal(size=dim))).tolist() for _ in range(passages)]
        chroma.add_chunks(
            ids=[f"{item_id}:{i}" for i in range(passages)],
            documents=[f"Passage {i} of paper {n} on {WORDS[n % 16]} methods." for i in range(passages)],
            metadatas=[{"item_id": item_id, "item_key": f"K{item_id}", "title": title(n), "year": 2000 + n % 24,
                        "tags": "", "collections": "", "chunk_idx": i, "pdf_path": ""} for i in range(passages)],
            embeddings=vectors)
        cited = py.sample([m for m in range(items) if m != n], min(CITES_PER_ITEM, items - 1))
        store.set_reference_text(item_id, "\n".join(
            f"[{k + 1}] Writer{m}, A. {title(m)}. Journal of Notes, {2000 + m % 24}." for k, m in enumerate(cited)))
    return FakeZotero(surnames)


def spread(label: str, times) -> str:
    times = sorted(times)
    p95 = times[min(len(times) - 1, int(round(0.95 * (len(times) - 1))))]
    return f"{label:<34}median {statistics.median(times):.4f} s   p95 {p95:.4f} s   (n={len(times)})"


def time_reads(chroma, store, ids):
    sample = random.Random(1).sample(ids, min(SAMPLE, len(ids)))
    read, near = [], []
    for item_id in sample:
        t = time.perf_counter()
        chroma.item_vectors(item_id)
        read.append(time.perf_counter() - t)
    for item_id in sample:
        t = time.perf_counter()
        store.nearest_items(item_id, 10)
        near.append(time.perf_counter() - t)
    print(spread("item_vectors (one item)", read))
    print(spread("nearest_items (k=10)", near))


def synthetic(args):
    with tempfile.TemporaryDirectory(prefix="measure_graph_") as tmp:
        chroma = ChromaClient(db_path=tmp, embedding_model_id="measure")
        store = GraphStore(chroma.fts_path)
        t = time.perf_counter()
        zlib = build_synthetic(chroma, store, args.items, args.passages, args.dim)
        print(f"synthetic index: {args.items} items x {args.passages} passages x {args.dim} dims "
              f"(built in {time.perf_counter() - t:.1f} s)")
        builder = GraphBuilder(chroma, store, zlib)
        t = time.perf_counter()
        builder.run()
        total = time.perf_counter() - t
        ids = list(store.facts())
        time_reads(chroma, store, ids)
        build = []
        for item_id in random.Random(2).sample(ids, min(SAMPLE, len(ids))):
            builder._passages.cache_clear()  # cold caches: the first build of an item pays for its own reads
            builder._vectors.cache_clear()
            t = time.perf_counter()
            builder.build_item(item_id)
            build.append(time.perf_counter() - t)
        print(spread("build_item (cold cache)", build))
        print(f"{'run() total':<34}{total:.2f} s for {len(ids)} items = {total / len(ids):.4f} s per item")
        # shortcut: linear in items; nearest_items scans every item vector, so the real figure is a bit higher, measure a larger index to check
        for n in (1000, 10000):
            print(f"{'projected for ' + format(n, ',') + ' items':<34}{total / len(ids) * n:.0f} s = {total / len(ids) * n / 60:.1f} min")
        kinds = {k: sum(1 for i in ids for l in store.links_for(i, kinds=[k]) if l.a == i) for k in ("cites", "similar")}
        print(f"{'links written':<34}cites {kinds['cites']}   similar {kinds['similar']}")
        # the temp folder goes when this block exits, error or not


def real(args):
    chroma = ChromaClient(db_path=args.chroma_path, embedding_model_id=args.model)
    store = GraphStore(chroma.fts_path)
    ids = [i for i in store.facts() if store.has_item_vector(i)]
    if not ids:
        sys.exit("No item vectors stored in this index: run the graph build on the copy first (nearest_items has nothing to scan).")
    print(f"index: {len(ids)} items with stored vectors (nearest_items scans only these)")
    time_reads(chroma, store, ids)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--items", type=int, default=200)
    p.add_argument("--passages", type=int, default=40, help="passages per item")
    p.add_argument("--dim", type=int, default=384)
    p.add_argument("--chroma-path", help="a COPY of an index folder, never a live profile folder (opening it writes tables)")
    p.add_argument("--model", help="embedding model id of that index (required with --chroma-path)")
    args = p.parse_args()
    if args.chroma_path:
        if not args.model:
            p.error("--chroma-path needs --model")
        real(args)
    else:
        synthetic(args)


if __name__ == "__main__":
    main()
