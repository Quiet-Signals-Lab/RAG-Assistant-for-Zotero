"""A model loaded with a small context: LM Studio reports it, passages are held to it, and the error says what to do."""

from unittest.mock import Mock, patch

import pytest
import requests

from backend.conversation_store import ConversationStore
from backend.clerk import Clerk
from backend.interface import ZoteroChatbot
from backend.model_providers.base import Message, ProviderContextError
from backend.model_providers.lmstudio import LMStudioProvider


# --- LM Studio provider ---------------------------------------------------------

def _listed(*ids):
    return Mock(data=[Mock(id=i) for i in ids])


def _api(loaded):
    """LM Studio's /api/v0/models reply, with the given {id: loaded_context_length}."""
    return Mock(status_code=200, json=lambda: {"data": [
        {"id": i, "state": "loaded", "loaded_context_length": n, "max_context_length": 32768} for i, n in loaded.items()]})


def _lmstudio_models(loaded, base_url="http://h:1234"):
    provider = LMStudioProvider()
    client = Mock()
    client.models.list.return_value = _listed(*loaded)
    with patch.object(provider, "_get_client", return_value=client), \
            patch("backend.model_providers.lmstudio.requests.get", return_value=_api(loaded)) as get:
        models = provider.list_models({"base_url": base_url})
    return {m.id: m.context_length for m in models}, get


def test_a_model_loaded_at_4096_reports_it_and_one_loaded_at_16384_does_not():
    assert _lmstudio_models({"small": 4096})[0] == {"small": 4096}
    assert _lmstudio_models({"big": 16384})[0] == {"big": None}


def test_a_server_without_the_endpoint_reports_no_context():
    provider = LMStudioProvider()
    client = Mock()
    client.models.list.return_value = _listed("qwen")
    for answer in (requests.ConnectionError("no such endpoint"), Mock(status_code=404)):
        with patch.object(provider, "_get_client", return_value=client), \
                patch("backend.model_providers.lmstudio.requests.get", side_effect=[answer] if isinstance(answer, Exception) else None, return_value=answer):
            models = provider.list_models({"base_url": "http://h:1234"})
        assert [m.context_length for m in models] == [None]


def test_the_context_is_asked_of_the_api_root_whether_or_not_the_base_url_ends_in_v1():
    for base in ("http://h:1234", "http://h:1234/v1", "http://h:1234/v1/"):
        _, get = _lmstudio_models({"qwen": 4096}, base_url=base)
        assert get.call_args.args[0] == "http://h:1234/api/v0/models"


def test_a_chat_that_exceeds_the_context_raises_a_context_error():
    provider = LMStudioProvider()
    client = Mock()
    client.chat.completions.create.side_effect = Exception("Context size has been exceeded.")
    with patch.object(provider, "_get_client", return_value=client):
        with pytest.raises(ProviderContextError):
            provider.chat({"base_url": "http://h:1234"}, "qwen", [Message(role="user", content="hi")])


# --- ZoteroChatbot.chat ---------------------------------------------------------

@pytest.fixture
def talk():
    with patch("backend.interface.ZoteroLibrary"), patch("backend.interface.ChromaClient"), \
            patch("backend.interface.GraphStore"), patch("backend.interface.ConversationStore"):
        bot = ZoteroChatbot(db_path="/nowhere/zotero.sqlite", chroma_path="/nowhere")
    bot.zlib.get_bibliographic.side_effect = lambda ids: {
        i: {"item_id": i, "item_key": f"KEY{i}", "title": f"Title {i}", "group_id": None} for i in ids}
    bot.chroma.item_exists.return_value = True
    bot.conversation_store = ConversationStore()
    bot.provider_manager = Mock()
    bot.provider_manager.active_provider_id = "test"
    bot.provider_manager.chat.return_value = Mock(content="Answer [1].")
    bot._get_context_char_budget = lambda: 24_000
    bot.chat_clerk = Clerk(None)
    bot.graph = Mock()
    bot.graph.linked.return_value = {}
    bot.graph.citing_passages.return_value = []
    return bot


def _found(bot, passages):
    """Search results: one (item, text) per passage, one paper per item."""
    docs = [text for _, text in passages]
    metas = [{"item_id": i, "title": f"Title {i}", "year": 2020, "page": 1} for i, _ in passages]
    bot.chroma.query_hybrid_rrf.side_effect = None
    bot.chroma.query_hybrid_rrf.return_value = {"documents": [docs], "metadatas": [metas]}


def _rerank_all(query, docs, top_k=None):
    return [(i, 5.0 - i) for i in range(len(docs))][:top_k]


def _ask(bot, passages):
    _found(bot, passages)
    with patch("backend.interface.rerank_passages", _rerank_all):
        return bot.chat("How do agents re-identify people from anonymised interview transcripts?", session_id="s")


def test_a_small_budget_leaves_passages_out_but_keeps_at_least_one(talk):
    bot = talk
    bot._get_context_char_budget = lambda: 3_000
    long_text = "a long passage about re-identification. " * 40  # about 1,500 characters each
    out = _ask(bot, [(i, long_text) for i in range(1, 6)])
    assert 1 <= len(out["snippets"]) < 5


def test_neighbouring_text_is_added_only_into_the_room_the_passages_leave(talk):
    bot = talk
    bot._passage_room = lambda: 100
    snippets = [{"snippet": "b" * 40}, {"snippet": "e" * 40}]
    metas = [{"item_id": "1", "chunk_idx": 1}, {"item_id": "2", "chunk_idx": 1}]
    bot.chroma._hydrate.return_value = {"1:0": ("a" * 9, {}), "1:2": ("c" * 9, {}), "2:0": ("d" * 9, {}), "2:2": ("f" * 9, {})}
    bot._widen(snippets, metas)  # 80 of 100 taken: the first passage's neighbours (20 with the spaces) fit, the second's do not
    assert snippets[0]["context"] == "a" * 9 + " " + "b" * 40 + " " + "c" * 9 and "context" not in snippets[1]


def test_the_full_budget_sends_every_short_passage(talk):
    passages = [(i, f"passage about riders in item {i}") for i in range(1, 6)]
    out = _ask(talk, passages)
    assert len(out["snippets"]) == 5


def test_a_context_error_asks_for_a_reload_in_lmstudio_and_forgets_the_length(talk):
    bot = talk
    bot.provider_manager.active_provider_id = "lmstudio"
    bot.provider_manager.get_active_model.return_value = "qwen/qwen3-8b"
    bot.__dict__["_context_lengths"] = {("lmstudio", "qwen/qwen3-8b"): 4096}
    bot.provider_manager.chat.side_effect = ProviderContextError("Context size has been exceeded.")
    _found(bot, [(1, "passage about riders in item 1")])
    with patch("backend.interface.rerank_passages", _rerank_all):
        out = bot.chat("How do agents re-identify people?", session_id="s")
    reply = out["summary"]
    assert reply.startswith("Context Too Long\n\n")
    assert "reload the model with a longer context length" in reply
    assert ("lmstudio", "qwen/qwen3-8b") not in bot.__dict__["_context_lengths"]
