"""Tests for ZoteroChatbot's indexing worker: progress accounting, incremental
filtering and full-reindex replacement. Chroma, Zotero, PDF extraction and
embeddings are all mocked."""

from unittest.mock import Mock, patch

import numpy as np
import pytest

from backend.interface import ZoteroChatbot
from backend.zoteroitem import ZoteroItem


def _item(item_id, pdf_path="/pdfs/x.pdf", **extra):
    return ZoteroItem(filepath=pdf_path, metadata={**extra,
        "item_id": str(item_id), "title": f"T{item_id}", "authors": "A", "tags": "", "collections": "",
        "date": "2020", "item_type": "journalArticle", "pdf_path": pdf_path,
    })


@pytest.fixture
def bot():
    b = ZoteroChatbot.__new__(ZoteroChatbot)
    b.zlib = Mock()
    b.chroma = Mock()
    b.graph_store = Mock()
    b.graph_builder = Mock()
    b.chroma.get_indexed_item_ids.return_value = set()
    b.embedding_model_id = "test"
    b.is_indexing = False
    b._cancel_indexing = False
    b.excluded_collections = b.excluded_tags = b.excluded_item_types = []
    b.index_progress = {"processed_items": 0, "total_items": 0, "start_time": None, "elapsed_seconds": 0,
                        "eta_seconds": None, "skipped_items": 0, "mode": "full", "skip_reasons": [], "error": None}
    return b


def _run(bot, incremental, pages_by_path, exists=lambda p: True, embed=None):
    """Run the worker synchronously with PDF text and embeddings mocked."""
    def pdf_factory(path):
        m = Mock()
        pages = pages_by_path[path]
        if isinstance(pages, Exception):
            m.extract_blocks.side_effect = pages
        else:
            m.extract_blocks.return_value = [{"page": p["page_num"], "text": p["text"], "heading": False} for p in pages]
        return m

    with patch("backend.interface.PDF", side_effect=pdf_factory), \
         patch("backend.interface.os.path.exists", side_effect=exists), \
         patch("backend.interface.get_embeddings_batch",
               side_effect=embed or (lambda chunks, mid: [np.zeros(4, dtype=np.float32) for _ in chunks])), \
         patch("backend.interface.get_embedding_dimension", return_value=4):
        bot._index_library_worker(incremental)


def test_every_item_is_counted_once_including_textless_pdfs(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [
        _item(1, "/a.pdf"), _item(2, "/b.pdf"), _item(3, "/c.pdf"), _item(4, "/missing.pdf"),
    ]
    _run(bot, incremental=False, pages_by_path={
        "/a.pdf": [{"page_num": 1, "text": "Hello world. This is a test."}],
        "/b.pdf": [],                        # scanned PDF, no text layer
        "/c.pdf": RuntimeError("corrupt"),   # extraction failure
    }, exists=lambda p: p != "/missing.pdf")
    p = bot.index_progress
    assert p["processed_items"] == p["total_items"] == 4
    assert len(p["skip_reasons"]) == 3
    assert any("no extractable text" in r for r in p["skip_reasons"])
    assert any("PDF not found" in r for r in p["skip_reasons"])
    assert any("corrupt" in r for r in p["skip_reasons"])
    assert p["error"] is None
    assert bot.is_indexing is False
    bot.chroma.add_chunks.assert_called_once()
    kwargs = bot.chroma.add_chunks.call_args.kwargs
    assert kwargs["ids"] == ["1:0"]
    assert kwargs["metadatas"][0]["item_id"] == "1"
    assert kwargs["metadatas"][0]["year"] == 2020
    assert kwargs["metadatas"][0]["page"] == 1
    bot.chroma.build_bm25_index.assert_called_once()


def test_full_mode_replaces_existing_chunks(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/a.pdf")]
    _run(bot, incremental=False, pages_by_path={"/a.pdf": [{"page_num": 1, "text": "x y z."}]})
    bot.chroma.delete_item.assert_called_once_with("1")


def test_incremental_mode_skips_indexed_items(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/a.pdf"), _item(2, "/b.pdf")]
    bot.chroma.get_indexed_item_ids.return_value = {"1"}
    _run(bot, incremental=True, pages_by_path={"/b.pdf": [{"page_num": 3, "text": "new text."}]})
    p = bot.index_progress
    assert p["total_items"] == 1 and p["processed_items"] == 1
    assert p["skipped_items"] == 1
    bot.chroma.delete_item.assert_not_called()
    assert bot.chroma.add_chunks.call_args.kwargs["ids"] == ["2:0"]


def test_all_items_failing_names_the_commonest_reason(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/a.pdf"), _item(2, "/b.pdf"), _item(3, "/c.pdf")]
    _run(bot, incremental=False, pages_by_path={"/a.pdf": [], "/b.pdf": []}, exists=lambda p: p != "/c.pdf")
    error = bot.index_progress["error"]
    assert error.startswith("All 3 items failed to index. Most common reason (2 of 3): PDF has no extractable text")
    bot.chroma.build_bm25_index.assert_not_called()


def test_a_repeated_machine_failure_stops_indexing_early(bot):
    """The out-of-memory run: 958 items each failed the same way, one by one."""
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(i, f"/{i}.pdf") for i in range(20)]

    def out_of_memory(chunks, mid):
        raise RuntimeError("MPS backend out of memory")

    _run(bot, incremental=False, pages_by_path={f"/{i}.pdf": [{"page_num": 1, "text": "Some text."}] for i in range(20)},
         embed=out_of_memory)
    p = bot.index_progress
    assert p["processed_items"] == 5 and p["total_items"] == 20
    assert p["error"].startswith("Indexing stopped: 5 items in a row failed the same way")
    assert "MPS backend out of memory" in p["error"] and bot.is_indexing is False


def test_problems_with_single_pdfs_never_stop_indexing(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(i, f"/{i}.pdf") for i in range(8)]
    _run(bot, incremental=False, pages_by_path={f"/{i}.pdf": [] for i in range(7)} | {"/7.pdf": [{"page_num": 1, "text": "Text."}]})
    p = bot.index_progress
    assert p["processed_items"] == 8 and p["error"] is None


def test_models_never_run_on_apples_gpu():
    from backend.embed_utils import model_device
    with patch("torch.cuda.is_available", return_value=False), patch("torch.backends.mps.is_available", return_value=True):
        assert model_device() == "cpu"
    with patch("torch.cuda.is_available", return_value=True):
        assert model_device() == "cuda"


def test_locked_database_is_reported(bot):
    bot.zlib.search_parent_items_with_pdfs.side_effect = Exception("database is locked")
    _run(bot, incremental=True, pages_by_path={})
    assert "close Zotero" in bot.index_progress["error"]
    assert bot.is_indexing is False


def test_cancellation_stops_the_loop(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/a.pdf"), _item(2, "/b.pdf")]
    bot._cancel_indexing = True
    _run(bot, incremental=False, pages_by_path={})
    assert bot.index_progress["processed_items"] == 0
    assert bot._cancel_indexing is False


def test_a_full_reindex_keeps_an_item_whose_pdf_cannot_be_read_today(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/unplugged.pdf"), _item(2, "/b.pdf")]
    _run(bot, incremental=False, pages_by_path={"/b.pdf": [{"page_num": 1, "text": "Hello world. This is a test."}]},
         exists=lambda p: p == "/b.pdf")
    bot.chroma.delete_item.assert_called_once_with("2")



def test_chunks_carry_the_items_group_id_and_zero_for_my_library(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [
        _item(1, "/a.pdf", group_id=555), _item(2, "/b.pdf", group_id=None), _item(3, "/c.pdf")]
    page = [{"page_num": 1, "text": "Hello world. This is a test."}]
    _run(bot, incremental=False, pages_by_path={"/a.pdf": page, "/b.pdf": page, "/c.pdf": page})
    groups = {m["item_id"]: m["group_id"] for c in bot.chroma.add_chunks.call_args_list for m in c.kwargs["metadatas"]}
    assert groups == {"1": 555, "2": 0, "3": 0}


def test_reference_list_text_is_kept_for_connections(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/a.pdf")]
    with patch("backend.interface.reference_text", return_value="REFS"):
        _run(bot, incremental=False, pages_by_path={"/a.pdf": [{"page_num": 1, "text": "Hello world. This is a test."}]})
    bot.graph_store.set_reference_text.assert_called_once_with("1", "REFS")


def test_failing_reference_text_write_does_not_skip_the_item(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/a.pdf")]
    bot.graph_store.set_reference_text.side_effect = RuntimeError("disk full")
    _run(bot, incremental=False, pages_by_path={"/a.pdf": [{"page_num": 1, "text": "Hello world. This is a test."}]})
    assert bot.index_progress["skip_reasons"] == []


def test_graph_are_built_after_indexing_adds_papers(bot):
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/a.pdf")]
    _run(bot, incremental=False, pages_by_path={"/a.pdf": [{"page_num": 1, "text": "Hello world. This is a test."}]})
    bot.graph_builder.start.assert_called_once_with()


def test_the_graph_builder_is_paused_and_waited_for_before_anything_is_indexed(bot):
    order = []
    bot.graph_builder.hold.side_effect = lambda: order.append("pause")  # hold keeps the started model steps
    bot.graph_builder.wait.side_effect = lambda: order.append("wait")
    bot.chroma.add_chunks.side_effect = lambda **kw: order.append("add_chunks")
    bot.graph_builder.start.side_effect = lambda: order.append("start")
    bot.zlib.search_parent_items_with_pdfs.return_value = [_item(1, "/a.pdf")]
    _run(bot, incremental=False, pages_by_path={"/a.pdf": [{"page_num": 1, "text": "Hello world. This is a test."}]})
    assert order == ["pause", "wait", "add_chunks", "start"]
