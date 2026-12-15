"""Index the library with another embedding model into a copy of the index, in-process.

How a model change is measured before it costs the reader a reindex: the copy gets a
second collection beside the one it has (collections and keyword stores are per model),
eval_retrieval.py and eval_turns.py score both, and the live index is not opened.

    cp -R ~/.zotero-llm/profiles/default/chroma /path/to/copy
    python scripts/reindex_copy.py --chroma /path/to/copy --embedding bge-base

Reads Zotero's database and the PDFs, as indexing in the app does. Safe to stop and run
again: papers already indexed in the copy are skipped.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from eval_retrieval import PROFILE, build_bot  # noqa: E402

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--chroma", required=True, help="the copy of the index directory; never the live one")
    parser.add_argument("--embedding", required=True, help="embedding model id to index with")
    parser.add_argument("--zotero", help="zotero.sqlite path (default: from settings)")
    args = parser.parse_args()
    settings = json.loads((PROFILE / "settings.json").read_text())
    if Path(args.chroma).resolve() == Path(settings["chromaPath"]).expanduser().resolve():
        sys.exit("--chroma is the live index; copy it first")

    bot = build_bot(args)
    bot.wire_graph()
    bot.start_indexing(incremental=True, excluded_collections=settings.get("excludedCollections") or [],
                       excluded_tags=settings.get("excludedTags") or [],
                       excluded_item_types=settings.get("excludedItemTypes") or [])
    while bot.is_indexing:
        time.sleep(60)
        p = bot.index_progress
        print(f"{p['processed_items']}/{p['total_items']} papers, {p['skipped_items']} skipped, "
              f"{round((time.time() - (p['start_time'] or time.time())) / 60)} min", flush=True)
    if bot.index_progress["error"]:
        sys.exit(bot.index_progress["error"])
    print("indexed; building the links between papers", flush=True)
    bot.graph_builder.wait()  # indexing starts it again when it ends
    print(json.dumps(bot.graph_builder.status(), default=str)[:400])
