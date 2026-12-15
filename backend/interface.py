# interface.py

from backend.zotero_dbase import ZoteroLibrary
from backend.zoteroitem import ZoteroItem
from backend.pdf import PDF
from backend.chunking import chunk_blocks, context_header, reference_text
from backend.vector_db import ChromaClient, POOL_PER_ITEM
from backend.graph.store import GraphStore
from backend.graph.aspects import count_unlabelled, fill_cells, label_item
from backend.graph.builder import GraphBuilder
from backend.graph.jobs import PICK_CANDIDATES
from backend.graph.service import GraphService
from backend.graph.things import (DESCRIBE_PER_PAPER, KIND_OF_PER_PAPER, PASSAGES_PER_PAPER, SAME_CHECKS_PER_PAPER,
                                  ThingBuilder, Things)
from backend.metadata_utils import year_of
from backend.embed_utils import get_embeddings_batch, get_embedding_dimension, rerank_passages
from backend.model_providers import ProviderManager, Message
from backend.model_providers.base import (
    ResponseValidator, 
    ProviderRateLimitError, 
    ProviderAuthenticationError,
    ProviderContextError,
    ProviderError
)
from backend.conversation_store import ConversationStore
from backend.academic_prompts import AcademicPrompts, AcademicGenerationParams
from backend.citation_repair import repair as repair_citations
from backend import turn
from backend import refer
from backend.roles import roles_of
from backend.clerk import Clerk
import os
import re
from datetime import date
from collections import OrderedDict
from typing import Any, Dict, List, Optional
import threading
import time
import logging

logger = logging.getLogger(__name__)

REGROUP_STOP_WAIT = 10.0  # seconds stop_graph waits for a regroup to end; a model call under way may outlast it


# Failures that come from the machine, not the PDF: when these repeat, every
# remaining item would fail the same way, so indexing stops and says why.
_SYSTEMIC_FAILURES = ("Embedding generation failed", "Unexpected embedding dimension", "Failed to add to ChromaDB")
_STOP_AFTER_SYSTEMIC = 5


def _failure_summary(reasons, total):
    """The error for a run where nothing was indexed: the commonest real reason, not a guess."""
    from collections import Counter
    kinds = Counter(r.split(": ", 1)[-1].split(" - ")[0] for r in reasons)
    kind, n = kinds.most_common(1)[0]
    example = next(r.split(": ", 1)[-1] for r in reasons if r.split(": ", 1)[-1].startswith(kind))
    return f"All {total} items failed to index. Most common reason ({n} of {len(reasons)}): {example[:300]}"


class _SkipItem(Exception):
    """Raised inside _index_one with the reason an item could not be indexed."""

class ZoteroChatbot:
    def __init__(
        self, 
        db_path, 
        chroma_path,
        active_provider_id="ollama",
        active_model=None,
        credentials=None,
        embedding_model_id="bge-base",
        storage_path=None
    ):
        self.zlib = ZoteroLibrary(db_path, storage_path=storage_path)
        self.embedding_model_id = embedding_model_id
        # Pass embedding model ID to ChromaClient so it creates model-specific collections
        self.chroma = ChromaClient(chroma_path, embedding_model_id=embedding_model_id)
        
        # Initialize provider manager for LLM interactions
        self.provider_manager = ProviderManager(
            active_provider_id=active_provider_id,
            active_model=active_model,
            credentials=credentials or {}
        )
        self.wire_graph()  # after provider_manager: the graph builder's clerk uses it
        
        # Initialize conversation store for stateful chat
        self.conversation_store = ConversationStore()
        
        # Its own clerk for reading chat turns: a chat already sends the question and its passages
        # to the chosen provider, so it does not wait on deskClerkCloud as self.clerk does.
        self.chat_clerk = Clerk(self.provider_manager)
        self.chat_clerk.allow_cloud = True

        # The reference desk's small-model jobs (backend/clerk.py)
        self.clerk = Clerk(self.provider_manager)
        self._vocab = None
        self._vocab_at = 0.0
        
        # Indexing state for reporting progress via /index_status
        self.is_indexing = False
        # Cancellation flag for background indexing
        self._cancel_indexing = False
        # Exclusion rules to skip during indexing (set per-run by start_indexing)
        self.excluded_collections = []
        self.excluded_tags = []
        self.excluded_item_types = []
        # Optional: simple progress counter (chunks processed)
        self.index_progress = {
            "processed_items": 0,
            "total_items": 0,
            "start_time": None,
            "elapsed_seconds": 0,
            "skip_reasons": [],  # Track why items are skipped
            "eta_seconds": None,
            "error": None,  # Fatal error that stopped indexing
        }
        self._index_thread = None

    def stop_graph(self) -> None:
        """Hold the graph builder and wait for its thread; nothing to do when there is none.
        Switching profile or index is not the reader pausing, so the started model steps are kept."""
        builder = getattr(self, "graph_builder", None)
        if builder is not None:
            builder.hold()
            builder.wait()
        things = getattr(self, "graph_things", None)
        if things is not None:  # a regroup must not keep writing to the old index
            things.stop()
            things.wait(REGROUP_STOP_WAIT)

    def wire_graph(self) -> None:
        """(Re)build the graph's store, builder and service on the current search index.

        Call it again whenever self.chroma is replaced, or the graph keeps reading the old index.
        """
        old = getattr(self, "graph_builder", None)
        old_things = getattr(self, "graph_things", None)
        self.stop_graph()  # a running build must not keep writing to the old index
        store = self.graph_store = GraphStore(self.chroma.fts_path)
        chroma = self.chroma
        # Its own clerk: search sets allow_cloud on self.clerk from deskClerkCloud, which must not reach Connections.
        builder = self.graph_builder = GraphBuilder(chroma, store, self.zlib, clerk=Clerk(self.provider_manager),
                                                    answers=getattr(old, "answers", None))
        builder.online = getattr(old, "online", False)
        builder.cloud_consent = getattr(old, "cloud_consent", False)
        builder.model_steps["aspects"] = lambda item_id: label_item(item_id, store=store, chroma=chroma, ask=builder.ask)
        builder.model_estimates["aspects"] = lambda ids: (n := count_unlabelled(store, ids), n)
        builder.cell_step = lambda item_id, wanted: fill_cells(
            item_id, wanted, store=store, candidates=self.aspect_candidates, ask=builder.ask, wait=builder.wait_turn)
        corrections = self.graph.corrections if getattr(self, "graph", None) is not None else None
        maps = self.graph.maps if getattr(self, "graph", None) is not None else None
        things = self.graph_things = ThingBuilder(chroma, store, ask=builder.ask, corrections=lambda: self.graph.corrections)
        if old_things is not None:
            things.look_for = dict(old_things.look_for)
        builder.model_steps["things"] = things.build_item
        builder.on_pause = things.stop
        builder.model_estimates["things"] = lambda ids: (
            len(ids) * PASSAGES_PER_PAPER,
            len(ids) * (PASSAGES_PER_PAPER + DESCRIBE_PER_PAPER + SAME_CHECKS_PER_PAPER + KIND_OF_PER_PAPER))
        self.graph = GraphService(self.chroma, self.graph_store, corrections, maps)
        self.graph.things = Things(self.chroma, self.graph_store)
        self.graph.things.look_for = things.look_for

    def update_provider_settings(
        self,
        active_provider_id=None,
        active_model=None,
        credentials=None
    ):
        """Update the provider settings for this chatbot instance."""
        if active_provider_id:
            self.provider_manager.set_active_provider(active_provider_id, active_model)
        elif active_model:
            self.provider_manager.active_model = active_model
        
        if credentials:
            for provider_id, creds in credentials.items():
                self.provider_manager.set_credentials(provider_id, creds)

    def get_active_model_context_length(self) -> Optional[int]:
        """
        Get the context window size of the currently active model.

        Asked of the provider once per model: this runs two or three times per
        chat turn, and for a cloud provider each ask was a network call.

        Returns:
            Context length in tokens, or None if not available
        """
        try:
            provider = self.provider_manager.get_active_provider()
            model_id = self.provider_manager.get_active_model()
            key = (self.provider_manager.active_provider_id, model_id)
            known = self.__dict__.setdefault("_context_lengths", {})
            if key not in known:
                creds = self.provider_manager.get_credentials(self.provider_manager.active_provider_id)
                model_info = next((m for m in provider.list_models(creds) if m.id == model_id), None)
                known[key] = model_info.context_length if model_info else None
            return known[key]
        except Exception as e:
            # Log but don't fail - fall back to conservative defaults
            logger.debug(f"Could not determine model context length: {e}")
            return None

    def _get_context_char_budget(self) -> int:
        """
        Compute the character budget to pass to ConversationStore.context_for_turn.

        Uses 60 % of the active model's context window (reserving 40 % for the
        response and retrieval-prompt overhead).  Assumes ~4 chars per token as
        a conservative estimate for academic text.

        Returns a ceiling of 400 000 chars so we never send absurdly large
        payloads to models with very large windows.  There is intentionally
        NO floor: for small-context models (≤8k tokens) the computed budget
        accurately reflects their limits.  Callers must accept that on ≤8k
        models the system prompt + first-turn evidence alone may already
        exceed the budget; that is a known limitation documented in the README.
        """
        ctx_tokens = self.get_active_model_context_length()
        if ctx_tokens is None:
            # Unknown model — use a conservative 24 000 char (~6k token) default
            return 24_000
        budget = int(ctx_tokens * 4 * 0.60)  # 60 % of window, 4 chars/token
        return min(budget, 400_000)

    def get_retrieval_limits(self, is_focused: bool = False, max_sources_override: int = 0, broad: bool = False) -> Dict[str, int]:
        """
        Calculate appropriate retrieval limits based on active model's context window.

        Args:
            is_focused: Whether this is a focused query (filters active or ≤2 papers)
            broad: Whether the turn asks for an overview or a wider search: a larger
                pool, from which chat() takes one passage per paper before a second from any
            max_sources_override: When > 0, overrides the computed max_total_snippets cap.
                The other parameters (retrieval_k, rerank_top_k, max_snippets_per_paper)
                are derived proportionally so the pipeline can actually reach the target.

        Returns:
            Dict with retrieval_k, rerank_top_k, max_snippets_per_paper, max_total_snippets
        """
        context_length = self.get_active_model_context_length()

        # Define scaling tiers based on context window
        # Format: (max_context, base_multiplier)
        tiers = [
            (1000000, 5.0),   # XLarge: 1M+ tokens (Gemini 1.5 Pro)
            (200000, 4.0),    # Large: 200k tokens (Claude Opus)
            (100000, 3.0),    # Medium: 100k tokens (GPT-4 Turbo)
            (32000, 2.0),     # Small-Med: 32k tokens (GPT-4)
            (0, 1.0),         # Default: Unknown/small context
        ]

        # Find appropriate tier
        multiplier = 1.0
        if context_length:
            for threshold, mult in tiers:
                if context_length >= threshold:
                    multiplier = mult
                    break

        # Base limits (conservative for small-context models)
        if broad:
            base = {
                "retrieval_k": 40,
                "rerank_top_k": 24,
                "max_snippets_per_paper": 3,
                "max_total_snippets": 8,
            }
        elif is_focused:
            base = {
                "retrieval_k": 25,
                "rerank_top_k": 15,
                "max_snippets_per_paper": 8,
                "max_total_snippets": 10,
            }
        else:
            base = {
                "retrieval_k": 15,
                "rerank_top_k": 10,
                "max_snippets_per_paper": 3,
                "max_total_snippets": 6,
            }

        # Scale limits by multiplier
        scaled = {
            "retrieval_k": int(base["retrieval_k"] * multiplier),
            "rerank_top_k": int(base["rerank_top_k"] * multiplier),
            "max_snippets_per_paper": int(base["max_snippets_per_paper"] * multiplier),
            "max_total_snippets": int(base["max_total_snippets"] * multiplier),
        }

        # Apply user override: replace max_total_snippets and derive the other
        # parameters proportionally so the pipeline can actually reach the target.
        if max_sources_override > 0:
            override = max_sources_override
            scaled["max_total_snippets"] = override
            # Diversity cap: at least 2, roughly 1/3 of total (same ratio as base)
            scaled["max_snippets_per_paper"] = max(2, override // 3)
            # Fetch enough candidates to satisfy the override after reranking
            scaled["retrieval_k"] = max(scaled["retrieval_k"], override * 2)
            scaled["rerank_top_k"] = max(scaled["rerank_top_k"], override + 5)

        # Log for debugging
        provider_id = self.provider_manager.active_provider_id
        model_id = self.provider_manager.get_active_model()
        override_note = f", override={max_sources_override}" if max_sources_override > 0 else ""
        logger.info(
            f"Retrieval limits for {provider_id}/{model_id} "
            f"(context: {context_length or 'unknown'}{override_note}): {scaled}"
        )

        return scaled

    @staticmethod
    def _exclusion_sets(collections, tags, item_types):
        """Build cleaned exclude sets from raw setting lists."""
        def _clean(values):
            return {v.strip() for v in (values or []) if v and v.strip()}
        return _clean(collections), _clean(tags), _clean(item_types)

    @staticmethod
    def _item_is_excluded(it, excl_colls, excl_tags, excl_types):
        """True if an item matches any exclusion rule on any axis."""
        # ponytail: Zotero collections/tags are stored comma-joined (GROUP_CONCAT),
        # matching how they're written to Chroma metadata. Names containing commas
        # are not distinguishable here (existing limitation).
        def _split(v):
            return [x.strip() for x in (v or "").split(",") if x.strip()]
        item_type = (it['item_type'] or "").strip()
        return (any(c in excl_colls for c in _split(it['collections']))
                or any(t in excl_tags for t in _split(it['tags']))
                or (item_type and item_type in excl_types))

    def _apply_exclusions(self, raw_items):
        """Drop items matching any exclusion rule and purge any that were already
        indexed. Returns the items that should be indexed.

        An item is excluded if *any* of its collections or tags is in the
        exclude set, or its item type is excluded — even when it is also filed
        in a kept collection.
        """
        excl = self._exclusion_sets(self.excluded_collections, self.excluded_tags, self.excluded_item_types)
        if not any(excl):
            return raw_items

        kept, excluded_ids = [], []
        for it in raw_items:
            if self._item_is_excluded(it, *excl):
                excluded_ids.append(str(it['item_id']))
            else:
                kept.append(it)

        self.index_progress["excluded_items"] = len(excluded_ids)
        if excluded_ids:
            indexed = self.chroma.get_indexed_item_ids()
            purged = sum(self.chroma.delete_item(iid) for iid in excluded_ids if iid in indexed)
            msg = f"Exclusions: skipping {len(excluded_ids)} item(s) matching exclusion rules"
            if purged:
                msg += f", purged {purged} previously-indexed chunk(s)"
            logger.debug(msg)
        return kept

    def purge_excluded_items(self, excluded_collections=None, excluded_tags=None, excluded_item_types=None):
        """Delete already-indexed items matching the given exclusion rules from
        the vector store, so exclusions take effect without a reindex.

        Returns {"purged_items": int, "purged_chunks": int}.
        """
        excl = self._exclusion_sets(excluded_collections, excluded_tags, excluded_item_types)
        if not any(excl):
            return {"purged_items": 0, "purged_chunks": 0}

        raw_items = self.zlib.search_parent_items_with_pdfs()
        indexed = self.chroma.get_indexed_item_ids()
        purged_items = purged_chunks = 0
        for it in raw_items:
            iid = str(it['item_id'])
            if iid in indexed and self._item_is_excluded(it, *excl):
                purged_chunks += self.chroma.delete_item(iid)
                purged_items += 1
        if purged_items:
            logger.info(f"Exclusions: purged {purged_items} item(s) / {purged_chunks} chunk(s) from the index")
        return {"purged_items": purged_items, "purged_chunks": purged_chunks}

    @staticmethod
    def _year_of(meta) -> int:
        """0 means unknown."""
        return year_of(meta.get("date"))

    def _chunk_metadata(self, item, chunks):
        """Per-chunk metadata: primitives only, no None (ChromaDB rejects it)."""
        meta_src = item.metadata
        base = {
            "item_id": str(meta_src.get('item_id')),
            "item_key": meta_src.get("key") or "",
            "group_id": meta_src.get("group_id") or 0,  # 0 is My Library: Chroma rejects None
            "title": meta_src.get("title") or "",
            "authors": meta_src.get("authors") or "",
            "tags": meta_src.get("tags") or "",
            "collections": meta_src.get("collections") or "",
            "item_type": meta_src.get("item_type") or "",
            "year": self._year_of(meta_src),
            "pdf_path": meta_src.get("pdf_path") or "",
        }
        return [
            {**base, "chunk_idx": int(i), "page": chunk["page"] or 0, "section": chunk["section"][:80]}
            for i, chunk in enumerate(chunks)
        ]

    def _index_one(self, item, replace: bool = False) -> int:
        """Extract, chunk, embed and store one Zotero item. Returns the chunk
        count, or raises _SkipItem with the reason it could not be indexed.

        `replace` drops the item's old chunks, which an older chunking of the same PDF
        must not leave behind, but only once the new ones are ready: a PDF on a drive
        that is unplugged today keeps the passages it has."""
        item_id = str(item['item_id'])
        if not (item.filepath and os.path.exists(item.filepath)):
            raise _SkipItem(f"PDF not found at {item.filepath}")
        try:
            blocks = PDF(item.filepath).extract_blocks()
        except Exception as e:
            raise _SkipItem(f"PDF extraction failed - {e}")
        if not blocks:
            raise _SkipItem("PDF has no extractable text (scanned image without OCR?)")
        meta = item.metadata
        # Reference lists and number-only garble are never useful as passages, so they are not indexed.
        all_chunks = chunk_blocks(blocks, meta.get("title") or "")
        chunks = [c for c in all_chunks if c["kind"] == "body"]
        if not chunks:
            raise _SkipItem("No chunks created from pages data")
        texts = [c["text"] for c in chunks]
        # The vector sees which work and section the passage is from; the stored text does not.
        headed = [context_header(meta.get("title"), meta.get("authors"), self._year_of(meta), c["section"]) + c["text"]
                  for c in chunks]
        try:
            vectors = get_embeddings_batch(headed, self.embedding_model_id)
        except Exception as e:
            raise _SkipItem(f"Embedding generation failed - {e}")
        expected_dim = get_embedding_dimension(self.embedding_model_id)
        if vectors and len(vectors[0]) != expected_dim:
            raise _SkipItem(f"Unexpected embedding dimension {len(vectors[0])}, expected {expected_dim}")
        try:
            if replace:
                self.chroma.delete_item(item_id)
            self.chroma.add_chunks(
                ids=[f"{item_id}:{i}" for i in range(len(chunks))],
                documents=texts,
                metadatas=self._chunk_metadata(item, chunks),
                embeddings=vectors,
            )
        except Exception as e:
            raise _SkipItem(f"Failed to add to ChromaDB - {e}")
        # After the add, because a replace clears the item's connection rows. Derived data, so a failure here
        # does not skip an item whose passages are stored.
        try:
            self.graph_store.set_reference_text(item_id, reference_text(all_chunks))
        except Exception as e:
            logger.warning("Could not keep reference text for item %s: %s", item_id, e)
        return len(chunks)

    def _index_library_worker(self, incremental: bool):
        """Background indexing. Every item is counted exactly once in
        processed_items, whether it was indexed or skipped, so progress
        always reaches total_items."""
        progress = self.index_progress
        try:
            # A reindex clears an item's links mid-build; the builder starts again in the finally below,
            # with the model steps the reader started.
            self.graph_builder.hold()
            self.graph_builder.wait()
            progress["start_time"] = time.time()
            try:
                raw_items = self.zlib.search_parent_items_with_pdfs()
            except Exception as e:
                msg = str(e)
                progress["error"] = (
                    "Database is locked — please close Zotero completely before syncing."
                    if "database is locked" in msg.lower()
                    else f"Failed to access Zotero database: {msg}"
                )
                logger.error(progress["error"])
                return

            raw_items = self._apply_exclusions(raw_items)
            if incremental:
                indexed_ids = self.chroma.get_indexed_item_ids()
                progress["skipped_items"] = len(indexed_ids)
                raw_items = [it for it in raw_items if str(it['item_id']) not in indexed_ids]

            progress["total_items"] = len(raw_items)
            progress["processed_items"] = 0
            if not raw_items:
                if incremental:
                    logger.info("No new items to index.")
                else:
                    progress["error"] = "No items with PDFs found in Zotero library"
                    logger.warning(progress["error"])
                return
            logger.info("Indexing %d items (%s mode)", len(raw_items), progress.get("mode"))

            streak, stopped = 0, None
            for item in raw_items:
                if self._cancel_indexing:
                    break
                item_id = str(item['item_id'])
                try:
                    n = self._index_one(item, replace=not incremental)
                    logger.info("Indexed item %s with %d chunks", item_id, n)
                    streak = 0
                except _SkipItem as skip:
                    reason = f"Item {item_id}: {skip}"
                    logger.warning("Skipped %s", reason)
                    progress["skip_reasons"].append(reason)
                    streak = streak + 1 if str(skip).startswith(_SYSTEMIC_FAILURES) else 0
                    if streak >= _STOP_AFTER_SYSTEMIC:
                        stopped = (f"Indexing stopped: {streak} items in a row failed the same way, so the rest "
                                   f"would too. Your PDFs are not the problem. Last error: {str(skip)[:300]}")
                progress["processed_items"] += 1
                elapsed = time.time() - progress["start_time"]
                progress["elapsed_seconds"] = int(elapsed)
                done, total = progress["processed_items"], progress["total_items"]
                progress["eta_seconds"] = int(elapsed / done * (total - done))
                if stopped:
                    break

            successful = progress["processed_items"] - len(progress["skip_reasons"])
            if successful > 0:
                self.chroma.build_bm25_index()

            logger.info("=== Indexing summary (%s) ===", progress.get("mode"))
            logger.info("Total items attempted: %d", progress["total_items"])
            logger.info("Successfully indexed: %d", successful)
            logger.info("Skipped/Failed: %d", len(progress["skip_reasons"]))
            if stopped:
                progress["error"] = stopped
                logger.error(stopped)
            elif successful == 0 and progress["skip_reasons"]:
                progress["error"] = _failure_summary(progress["skip_reasons"], progress["total_items"])
                logger.error(progress["error"])
            for reason in progress["skip_reasons"][:10]:
                logger.info("  - %s", reason)
            if len(progress["skip_reasons"]) > 10:
                logger.info("  ... and %d more", len(progress["skip_reasons"]) - 10)
        except Exception as e:
            # Name the failing frame in the user-visible error: crash reports that
            # only carry str(e) (e.g. issue #79) can't be located without it.
            import traceback
            tb_last = traceback.extract_tb(e.__traceback__)[-1] if e.__traceback__ else None
            where = f" [{os.path.basename(tb_last.filename)}:{tb_last.lineno}]" if tb_last else ""
            progress["error"] = f"Indexing crashed: {e}{where}"
            logger.exception(progress["error"])
        finally:
            self.is_indexing = False
            self._cancel_indexing = False
            self.graph_builder.start()

    def start_indexing(self, incremental: bool = True, excluded_collections=None,
                       excluded_tags=None, excluded_item_types=None):
        """Start indexing in a background thread. No-op if already indexing.

        Args:
            incremental: If True, only index new items. If False, reindex everything.
            excluded_collections: Collection names whose items should be skipped.
            excluded_tags: Tag names whose items should be skipped.
            excluded_item_types: Zotero item types (e.g. "book") to skip.
                An item is skipped if it matches any rule on any of these axes.
        """
        if self.is_indexing:
            return
        self.excluded_collections = excluded_collections or []
        self.excluded_tags = excluded_tags or []
        self.excluded_item_types = excluded_item_types or []
        self.is_indexing = True
        self._cancel_indexing = False
        # Reset progress
        self.index_progress = {
            "processed_items": 0,
            "total_items": 0,
            "start_time": None,
            "elapsed_seconds": 0,
            "eta_seconds": None,
            "skipped_items": 0,
            "mode": "incremental" if incremental else "full",
            "skip_reasons": [],
            "error": None,  # Clear any previous errors
        }
        
        t = threading.Thread(target=self._index_library_worker, args=(incremental,), daemon=True)
        self._index_thread = t
        t.start()

    def cancel_indexing(self):
        """Signal cancellation for the running indexing job."""
        if not self.is_indexing:
            return
        self._cancel_indexing = True

    def build_search_prompt(self, user_query: str) -> str:
        """The text that is searched: the query in American spelling with the other spellings of its
        words (backend/spelling.py), so "de-anonymisation" also finds "deanonymization"."""
        from backend import spelling

        base = spelling.american(user_query.strip())
        return " ".join([base, *spelling.variants(base)])


    def _build_filter(
        self,
        query,
        filter_item_ids=None,
        use_metadata_filters=False,
        manual_filters=None,
        provider_manager=None,
        extracted=None,
        exclude_item_ids=None,
    ):
        """Combine item ids, manual filters and filters read from the query into one where clause.

        `extracted` is a scope already read from the query (the desk reads it itself);
        `exclude_item_ids` leaves those items out.

        `provider_manager=None` keeps extraction to the regex pass, so no model runs.

        Returns (where, extracted, item_where): `extracted` is what was read from the
        query (None when nothing was) and `item_where` is the item-id scope alone, the
        place to fall back to when an extracted filter matches nothing.
        """
        from backend.metadata_extractor import extract_metadata_filters
        from backend.metadata_utils import build_metadata_where_clause, merge_where_clauses

        def clause(f):
            return build_metadata_where_clause(
                year_min=f.get("year_min"),
                year_max=f.get("year_max"),
                tags=f.get("tags"),
                collections=f.get("collections"),
                title=f.get("title"),
                author=f.get("author"),
                item_types=f.get("item_types"),
            )

        metadata_where = None
        if extracted:
            metadata_where = clause(extracted)
        elif use_metadata_filters:
            found = extract_metadata_filters(query, provider_manager)
            if found["has_filters"]:
                extracted = found
                metadata_where = clause(found)
                logger.debug(f"METADATA FILTERS (extracted): {found}")
        if manual_filters:
            metadata_where = merge_where_clauses(metadata_where, clause(manual_filters))
            logger.debug(f"METADATA FILTERS (manual): {manual_filters}")

        item_where = {"item_id": {"$in": list(filter_item_ids)}} if filter_item_ids else None
        if exclude_item_ids:
            item_where = merge_where_clauses(item_where, {"item_id": {"$nin": list(exclude_item_ids)}})
        return merge_where_clauses(item_where, metadata_where), extracted or None, item_where

    def _search_and_rerank(self, query, where, k, rerank_top_k, fallback_where=None, scoped_per_item=POOL_PER_ITEM, per_item=None):
        """Hybrid search (RRF) under `where`, then cross-encoder rerank.

        When the search finds nothing and `fallback_where` differs from `where`, it
        retries once under `fallback_where`. Pass `fallback_where=where` for no fallback.
        `per_item` caps the passages of any one paper in the pool, whatever the scope.

        Returns (docs, metas, scores, fell_back), with `scores` the reranker's raw
        logits in the same order as `docs`.
        """
        search = self.chroma.query_hybrid_rrf
        search_prompt = self.build_search_prompt(query)

        def run(w):
            pool = per_item or (scoped_per_item if w else POOL_PER_ITEM)
            results = search(query=search_prompt, k=k, where=w, embedding_model_id=self.embedding_model_id, per_item=pool) or {}
            return (results.get("documents") or [[]])[0] or [], (results.get("metadatas") or [[]])[0] or []

        docs, metas = run(where)
        fell_back = False
        if not docs and fallback_where != where:
            logger.debug("FALLBACK: extracted filter returned 0 results, retrying without it")
            docs, metas = run(fallback_where)
            fell_back = True

        scores = []
        if docs:
            # The reranker judges the passage with its work and section named, as the embedder did.
            headed = [context_header(m.get("title"), m.get("authors"), m.get("year"), m.get("section", "")) + d
                      for d, m in zip(docs, metas)]
            from backend import spelling
            ranked = rerank_passages(spelling.american(query), headed, top_k=rerank_top_k)
            docs = [docs[i] for i, _ in ranked]
            metas = [metas[i] for i, _ in ranked]
            scores = [float(score) for _, score in ranked]
        return docs, metas, scores, fell_back

    LINKED_SEEDS = 5  # the top papers of a search whose links are followed
    LINKED_ITEMS = 8  # linked papers that are then searched for passages
    CITING_PER_SEED = 8   # stored citing passages taken for each top paper
    CITING_PASSAGES = 24  # and in all: each costs one reranker pass

    def _linked_items(self, seeds, exclude=(), limit=LINKED_ITEMS):
        """Papers the graph links to `seeds` (GraphService.linked), or {} when there is no graph to ask."""
        graph = getattr(self, "graph", None)
        if graph is None or not seeds:
            return {}
        try:
            found = graph.linked(list(seeds), exclude=exclude)
        except Exception as e:  # the graph helps a search; it must not fail one
            logger.warning("Could not read the graph's links: %s", e)
            return {}
        return dict(list(found.items())[:limit])

    def _linked_passages(self, query, linked, manual_filters=None, extracted=None, per_item=2):
        """The passages of the `linked` papers that best match `query`, reranked: (docs, metas, scores)."""
        where, _, _ = self._build_filter(query, filter_item_ids=list(linked), manual_filters=manual_filters, extracted=extracted)
        n = per_item * len(linked)
        docs, metas, scores, _ = self._search_and_rerank(query, where=where, k=n, rerank_top_k=n, fallback_where=where, per_item=per_item)
        return docs, metas, scores

    def _citing_passages(self, query, seeds, have):
        """The passages in which other papers cite the search's top papers, scored against `query`: (docs, metas, scores).

        `have`: (item id, chunk index) of the passages the turn already holds, which are not taken again.
        """
        graph = getattr(self, "graph", None)
        if graph is None or not seeds:
            return [], [], []
        try:
            ids = graph.citing_passages(list(seeds), per_item=self.CITING_PER_SEED)[: self.CITING_PASSAGES]
            if not ids:
                return [], [], []
            found = self.chroma._hydrate(ids)
            picked = []
            for cid in ids:
                if cid not in found:
                    continue
                text, meta = found[cid]
                if text and (str(meta.get("item_id")), meta.get("chunk_idx")) not in have:
                    picked.append((text, meta))
            if not picked:
                return [], [], []
            from backend import spelling
            headed = [context_header(m.get("title"), m.get("authors"), m.get("year"), m.get("section", "")) + t
                      for t, m in picked]
            ranked = rerank_passages(spelling.american(query), headed)
            return ([picked[i][0] for i, _ in ranked], [picked[i][1] for i, _ in ranked],
                    [float(score) for _, score in ranked])
        except Exception as e:  # the graph helps a search; it must not fail one
            logger.warning("Could not read the passages that cite the search's papers: %s", e)
            return [], [], []

    def _with_linked(self, query, docs, metas, scores, exclude=(), also_seed=(), manual_filters=None, extracted=None):
        """A search's passages together with those of the papers the graph links to its top papers, best first.

        A linked paper's passages are ranked with the rest by reranker score, so the paper
        enters only when one of its passages competes. Also the passages in which other papers cite the top
        papers, which a search on other words does not find: of 44 answering papers the chat missed on questions
        that connect two papers, 24 had a stored citing passage that answers the question (2026-12-15).
        Returns (docs, metas, scores, linked ids).
        """
        found = list(dict.fromkeys(str(m.get("item_id")) for m in metas if m.get("item_id")))
        seeds = found[: self.LINKED_SEEDS] + [i for i in also_seed if i not in found]
        linked = self._linked_items(seeds, exclude=set(exclude) | set(found))
        more_docs, more_metas, more_scores = self._linked_passages(query, linked, manual_filters, extracted) if linked else ([], [], [])
        c_docs, c_metas, c_scores = [], [], []
        if not manual_filters and not extracted:  # a filtered turn gets no passages from outside its filter
            have = {(str(m.get("item_id")), m.get("chunk_idx")) for m in list(metas) + list(more_metas)}
            c_docs, c_metas, c_scores = self._citing_passages(query, seeds, have)
            keep = [i for i, m in enumerate(c_metas) if str(m.get("item_id")) not in set(exclude)]
            c_docs, c_metas, c_scores = ([xs[i] for i in keep] for xs in (c_docs, c_metas, c_scores))
        if not linked and not c_docs:
            return docs, metas, scores, set()
        ranked = sorted(zip(list(scores) + more_scores + c_scores, list(docs) + more_docs + c_docs,
                            list(metas) + more_metas + c_metas), key=lambda t: -t[0])
        cited = {str(m.get("item_id")) for m in c_metas} - set(found)
        return ([d for _, d, _ in ranked], [m for _, _, m in ranked], [s for s, _, _ in ranked], set(linked) | cited)

    LENS_PAPERS = 4  # papers a request for a kind of passage reads, in the order the search ranked them
    LENS_PER_PAPER = 2
    KEEP_ASK_BELOW = 5.4   # a source whose best passage scores under Search's "strong" is asked about (desk.BAND_CUTOFFS)
    KEEP_MAX_CALLS = 8

    def _by_lens(self, subject, lens, docs, metas):
        """For a request about a kind of passage ("their limitations"): of each of the first papers the search ranked, its
        passages of those roles that best match `subject`, with its best ordinary passage between them. A paper with
        none of those roles keeps the passages the search chose. Returns (docs, metas).

        The papers passed the floor on their own words, so their role passages are not held to it again.
        """
        # Tried and left out: papers with a role passage first among the first eight. Cues are common enough that it only
        # demoted the best paper on the subject (gold_hit 0.899 to 0.891, 2026-12-14).
        from backend import spelling
        picked = []
        for item in list(dict.fromkeys(str(m.get("item_id")) for m in metas))[: self.LENS_PAPERS]:
            own = [(d, m) for d, m in zip(docs, metas) if str(m.get("item_id")) == item]
            ids = self.chroma.collection.get(where={"item_id": item}, include=[])["ids"]
            role = [(t, m) for t, m in self.chroma._hydrate(ids).values() if set(lens) & roles_of(t, m.get("section"))]
            if not role:
                picked += own
                continue
            start = len(picked)
            headed = [context_header(m.get("title"), m.get("authors"), m.get("year"), m.get("section", "")) + t for t, m in role]
            best = [role[i] for i, _ in rerank_passages(spelling.american(subject), headed, top_k=self.LENS_PER_PAPER)]
            for d, m in best[:1] + own[:1] + best[1:]:
                if all(d != x for x, _ in picked[start:]):  # the best ordinary passage may be one of the role ones
                    picked.append((d, m))
        return [d for d, _ in picked], [m for _, m in picked]

    def _keep_sources(self, question, docs, metas, scores):
        """The passages with the sources a small model says are not about `question` taken out (clerk_jobs.KEEP_SOURCE).

        Each paper whose best passage scores under KEEP_ASK_BELOW is asked about once, in the order the search ranked
        them, with its title and that passage; the first KEEP_MAX_CALLS are asked and the rest stay. The model can
        only remove: with none set up, an unusable reply or a timeout the paper stays. Returns (docs, metas, scores).
        """
        from backend import clerk_jobs
        papers = {}
        for i, m in enumerate(metas):
            papers.setdefault(str(m.get("item_id")), []).append(i)
        asked, gone = 0, set()
        for idx in papers.values():
            top = max(idx, key=lambda i: scores[i])
            if scores[top] >= self.KEEP_ASK_BELOW:
                continue
            if asked == self.KEEP_MAX_CALLS:
                break
            asked += 1
            job_input = clerk_jobs.keep_source_input(question, metas[top].get("title") or "", docs[top])
            if not self.chat_clerk.run(clerk_jobs.KEEP_SOURCE, job_input).value:
                gone.update(idx)
        logger.debug(f"KEEP SOURCES: asked {asked} papers, removed {sum(1 for idx in papers.values() if gone.issuperset(idx))}")
        keep = [i for i in range(len(docs)) if i not in gone]
        return [docs[i] for i in keep], [metas[i] for i in keep], [scores[i] for i in keep]

    WIDEN_SHARE = 0.5  # of the context budget the widened passages may take

    def _passage_room(self) -> int:
        """The characters a turn's passages may take: the context budget less the system prompt and 1,000 for the
        question, the headings and the closing lines. A model loaded with 4,096 tokens failed on every answer (2026-12-15)."""
        return self._get_context_char_budget() - len(AcademicPrompts.get_system_prompt()) - 1_000

    def _widen(self, snippets, metas):
        """Gives each snippet a `context`: its passage joined, in reading order, to the passages just before and after it
        in the same section of the same paper. `metas[i]` is the chunk metadata of `snippets[i]`.

        A passage cut from its surroundings invites the model to fill in what is missing. The panels and the
        citation keep the passage that matched; only what the model reads is wider. Best passages first, until
        the widened text reaches WIDEN_SHARE of the context budget.
        """
        keys = [(str(m.get("item_id")), m.get("chunk_idx")) for m in metas]
        own = {k for k in keys if k[1] is not None}
        ids = list(dict.fromkeys(f"{item}:{n}" for item, idx in own for n in (idx - 1, idx + 1) if n >= 0))
        if not ids:
            return
        try:
            found = self.chroma._hydrate(ids)
        except Exception as e:
            logger.warning(f"WIDEN: neighbouring passages could not be read, answering from the passages alone: {e}")
            return
        cap = self.WIDEN_SHARE * self._get_context_char_budget()
        spare = self._passage_room() - sum(len(s["snippet"]) for s in snippets)  # what the neighbouring text may add
        used, total, stopped = set(), 0, False
        for snippet, m, (item, idx) in zip(snippets, metas, keys):
            text = snippet["snippet"]
            if idx is not None and not stopped:
                section = m.get("section") or ""
                parts = {}
                for n in (idx - 1, idx + 1):
                    cid = f"{item}:{n}"
                    if n >= 0 and cid in found and (item, n) not in own and cid not in used \
                            and (found[cid][1].get("section") or "") == section:
                        parts[n] = found[cid][0]
                if parts:
                    context = " ".join(t for t in (parts.get(idx - 1), text, parts.get(idx + 1)) if t)
                    if total + len(context) > cap or len(context) - len(text) > spare:
                        stopped = True
                    else:
                        snippet["context"] = context
                        used.update(f"{item}:{n}" for n in parts)
                        total += len(context)
                        spare -= len(context) - len(text)
                        continue
            total += len(text)

    DESK_CONNECTED_SEEDS = 8  # the best results whose links are followed
    DESK_CONNECTED = 6

    def _connected_results(self, items, topic, manual_filters, extracted, exclude_item_ids, exclude_terms):
        """Papers the graph links to the best results. One already further down the list is marked
        there (`linked`); the rest are returned, each with its passages for the topic.

        A paper linked to two of the best results is shown whatever words it uses. Linked to one,
        its passage must match at least weakly: papers that cite a benchmark for their own ends
        were five of five connected papers for "position bias in LLM judges" (2026-12-10).
        """
        from backend import desk
        seeds = [it["item_id"] for it in items if it["band"] in ("strong", "good")][: self.DESK_CONNECTED_SEEDS]
        linked = self._linked_items(seeds, exclude=set(map(str, exclude_item_ids or [])), limit=None)
        listed = set()
        for it in items:
            listed.add(it["item_id"])
            if it["item_id"] in linked:
                it["linked"] = linked[it["item_id"]]
        absent = {i: c for i, c in linked.items() if i not in listed}
        absent = dict(list(absent.items())[: self.DESK_CONNECTED])
        if not absent:
            return []
        docs, metas, scores = self._linked_passages(topic, absent, manual_filters, extracted, per_item=4)
        kept = [i for i, (doc, meta) in enumerate(zip(docs, metas))
                if not desk.excluded(f"{(meta or {}).get('title', '')} {doc}", exclude_terms)]
        found = desk.build_bibliography([docs[i] for i in kept], [metas[i] for i in kept], [scores[i] for i in kept], topic,
                                        max_items=len(absent))
        for it in found:
            it["linked"] = absent[it["item_id"]]
            it["rank"] = 0  # not ranked: listed for its links
        found = [it for it in found if it["linked"]["of"] > 1 or it["band"] != desk.SEE_ALSO]
        return sorted(found, key=lambda it: -it["linked"]["of"])

    def aspect_candidates(self, item_id: str, phrase: str) -> List[Dict[str, Any]]:
        """The passages of one paper that best match `phrase`, best first. Holds no model gate."""
        where = {"item_id": {"$in": [item_id]}}
        docs, metas, _, _ = self._search_and_rerank(phrase, where=where, k=20, rerank_top_k=PICK_CANDIDATES,
                                                    fallback_where=where, scoped_per_item=20)
        return [{"id": f"{m['item_id']}:{m['chunk_idx']}", "text": d, "section": m.get("section") or "",
                 "page": m.get("page") or None} for d, m in zip(docs, metas)]

    # Reference desk retrieval is sized for reading, not for a model's context window.
    # Chunks are ~1,100 chars with no overlap, so an item has few of them and a strong
    # match fills fewer slots. Every retrieved passage is scored by the reranker, so the first
    # number is the cost: 60 ranks as well as 100 (nDCG@10 0.909 both; hard set 0.824 against
    # 0.830) and lists as many papers in 0.6 of the time. At 40 the list is a third shorter and
    # at 30 ranking falls by 0.013 (2026-12-14, scripts/eval_retrieval.py --depth).
    DESK_RETRIEVAL_K = 60
    DESK_RERANK_K = 60
    DESK_MAX_ITEMS = 30
    DESK_MAX_KNOWN_ITEMS = 3

    def search(
        self,
        query,
        manual_filters=None,
        use_metadata_filters=True,
        filter_item_ids=None,
        exclude_item_ids=None,
        read_with_model=False,
        read_timeout=None,
        with_connected=True,
    ):
        """Reference desk search: a ranked bibliography with its evidence.

        The request is read into topic and scope: by the clerk's model when
        `read_with_model` and a model is available, otherwise by matching the
        library's vocabulary. The search runs on the topic, the scope becomes
        filters, and scope that matches nothing is dropped and reported, so the
        UI never shows a chip that is silently not applied.

        With `with_connected` off the result has no `connected` and its items carry no `linked`:
        `connected_for` makes them from the items, and the UI asks for it once the list is shown.
        """
        from backend import clerk_jobs, desk

        started = time.perf_counter()
        query = (query or "").strip()
        manual_filters = manual_filters or {}

        reading, read_by, read_reason = None, None, ""
        data = clerk_jobs.read_query_input(query, self._vocabulary(), date.today())
        if use_metadata_filters:
            if read_with_model:
                result = self.clerk.run(clerk_jobs.READ_QUERY, data, timeout=read_timeout)
                reading, read_reason = result.value, result.reason
                read_by = "model" if result.source == "model" else "library"
            else:
                reading, read_by = data["library_reading"], "library"
        else:
            # Filters off (the reader removed a chip): the scope phrases still leave the search
            # text, since left in they cost the best passage most of its reranker score.
            reading = {"topic": data["library_reading"].get("topic")}
        read_done = time.perf_counter()

        extracted = desk.extracted_scope(reading)
        exclude = list(extracted.pop("exclude", [])) + list(manual_filters.get("exclude") or [])
        topic = (reading or {}).get("topic") or query

        where, extracted_or_none, _ = self._build_filter(
            topic, filter_item_ids=filter_item_ids, manual_filters=manual_filters,
            extracted=extracted, exclude_item_ids=exclude_item_ids,
        )
        base_where = where
        if extracted:
            base_where, _, _ = self._build_filter(
                topic, filter_item_ids=filter_item_ids, manual_filters=manual_filters,
                exclude_item_ids=exclude_item_ids,
            )
        docs, metas, scores, fell_back = self._search_and_rerank(
            topic, where=where, k=self.DESK_RETRIEVAL_K,
            rerank_top_k=self.DESK_RERANK_K, fallback_where=base_where,
        )
        if exclude:
            kept = [i for i, (doc, meta) in enumerate(zip(docs, metas))
                    if not desk.excluded(f"{(meta or {}).get('title', '')} {doc}", exclude)]
            docs, metas, scores = [docs[i] for i in kept], [metas[i] for i in kept], [scores[i] for i in kept]
        retrieved = time.perf_counter()

        # with the other spellings, so a passage's "deanonymization" is highlighted for "de-anonymisation"
        items = desk.build_bibliography(docs, metas, scores, self.build_search_prompt(topic), max_items=self.DESK_MAX_ITEMS)
        try:
            known = self._known_items(query)
        except Exception as e:
            logger.warning("Known-item lookup failed: %s", e)
            known = []
        # An item set aside (the source of "more like this") is not pinned back on top.
        known = [k for k in known if str(k["item_id"]) not in set(map(str, exclude_item_ids or []))]
        try:
            citations = self.zlib.get_bibliographic([it["item_id"] for it in items] + [k["item_id"] for k in known])
        except Exception as e:
            logger.warning("Could not read citations from the Zotero database: %s", e)
            citations = {}
        connected = self._connected_with_citations(items, topic, manual_filters, extracted, exclude_item_ids, exclude) if with_connected else []
        connected_done = time.perf_counter()
        for entry in items + known:
            entry["citation"] = citations.get(entry["item_id"])

        shown = dict(extracted)
        if reading and reading.get("exclude"):
            shown["exclude"] = reading["exclude"]
        return {
            "query": query,
            "scope": {
                "manual": manual_filters,
                "extracted": shown,
                "extracted_ignored": bool(extracted) and fell_back,
                "topic": topic,
                "read_by": read_by,
                "read_reason": read_reason,
            },
            "known_items": known,
            "items": items,
            **({"connected": connected} if with_connected else {}),
            "see_also_count": sum(1 for it in items if it["band"] == desk.SEE_ALSO),
            "timing_ms": {
                "read": round((read_done - started) * 1000),
                "retrieve": round((retrieved - read_done) * 1000),
                **({"connected": round((connected_done - retrieved) * 1000)} if with_connected else {}),
                "total": round((time.perf_counter() - started) * 1000),
            },
        }

    def _connected_with_citations(self, items, topic, manual_filters, extracted, exclude_item_ids, exclude_terms):
        connected = self._connected_results(items, topic, manual_filters, extracted, exclude_item_ids, exclude_terms)
        if connected:
            try:
                citations = self.zlib.get_bibliographic([it["item_id"] for it in connected])
            except Exception as e:
                logger.warning("Could not read citations from the Zotero database: %s", e)
                citations = {}
            for entry in connected:
                entry["citation"] = citations.get(entry["item_id"])
        return connected

    def connected_for(self, items, topic, manual_filters=None, extracted=None, exclude_item_ids=None):
        """The `connected` of a search made with `with_connected` off, from what that search returned:
        its items (`item_id`, `band`), `scope.topic` and `scope.extracted`. Returns the connected papers and
        `linked`, the mark each listed item gets for the links it has to the best results.
        """
        manual_filters = manual_filters or {}
        extracted = dict(extracted or {})
        exclude = list(extracted.pop("exclude", [])) + list(manual_filters.get("exclude") or [])
        items = [{"item_id": it["item_id"], "band": it["band"]} for it in items]
        connected = self._connected_with_citations(items, topic, manual_filters, extracted, exclude_item_ids, exclude)
        return {"connected": connected, "linked": {it["item_id"]: it["linked"] for it in items if "linked" in it}}

    VOCAB_TTL = 600  # seconds; tags and collections change rarely during a session

    def _vocabulary(self):
        """The library's names a request can refer to: authors, tags, collections, item types."""
        if self._vocab is not None and time.time() - self._vocab_at < self.VOCAB_TTL:
            return self._vocab
        try:
            vocab = {
                "authors": self.zlib.get_creator_last_names(),
                "tags": self.zlib.get_all_tags(),
                "collections": [c["name"] for c in self.zlib.get_all_collections()],
                "item_types": [t["name"] for t in self.zlib.get_all_item_types()],
                "common_tags": self.zlib.get_common_tags(),
            }
        except Exception as e:
            logger.warning("Could not read the library's vocabulary: %s", e)
            return {"authors": [], "tags": [], "collections": [], "item_types": [], "common_tags": set()}
        self._vocab, self._vocab_at = vocab, time.time()
        return vocab

    def annotate(self, query, items, also_try=True, themes=True, workers=2):
        """The clerk's work on a result list, yielded as each piece finishes.

        Events: {"type": "also_try"} and {"type": "themes"} in order of completion,
        then {"type": "done"} with counts. Closing the generator cancels work that
        has not started. The per-item note (clerk_jobs.NOTE) is not run since
        2026-10-13: one model call and an entailment check per result cost more
        than the notes were worth; the row keeps its extract.
        """
        import concurrent.futures
        from backend import clerk_jobs
        from backend.embed_utils import get_embeddings_batch

        started = time.perf_counter()
        counts = {"model": 0, "fallback": 0, "reasons": {}}
        listed = [it for it in items if it.get("band") != "see_also"]

        def also_try_task():
            # From the listed rows only: on a list of weak "see also" matches the suggestions
            # were those items' tags ("climate change" for medieval agriculture).
            data = clerk_jobs.also_try_input(query, listed, common=self._vocabulary()["common_tags"])
            if not data["candidates"]:
                return None, None
            result = self.clerk.run(clerk_jobs.ALSO_TRY, data)
            return result, {"type": "also_try", "suggestions": result.value, "source": result.source}

        def themes_task():
            groups = clerk_jobs.cluster_items(listed, embed=lambda texts: get_embeddings_batch(texts, self.embedding_model_id))
            if not groups:
                return None, None
            result = self.clerk.run(clerk_jobs.THEMES, {"groups": groups})
            return result, {
                "type": "themes",
                "source": result.source,
                "groups": [{"label": result.value.get(g["id"]), "item_ids": g["item_ids"]} for g in groups],
            }

        tasks = ([also_try_task] if also_try else []) + ([themes_task] if themes else [])

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="annotate")
        futures = [pool.submit(task) for task in tasks]
        try:
            for future in concurrent.futures.as_completed(futures):
                try:
                    result, event = future.result()
                except Exception as e:  # one failed job (an embedding error, say) must not end the others
                    logger.warning("Annotate job failed: %s", e)
                    counts["reasons"]["error"] = counts["reasons"].get("error", 0) + 1
                    continue
                if result is not None:
                    counts[result.source] += 1
                    if result.reason:
                        kind = result.reason.split(":")[0]
                        counts["reasons"][kind] = counts["reasons"].get(kind, 0) + 1
                        # The first full reason of each kind, so "why the fallback" can be answered.
                        counts.setdefault("detail", {}).setdefault(kind, result.reason)
                if event is not None:
                    yield event
        finally:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)

        yield {"type": "done", "counts": counts, "model": self.clerk.model(), "ms": round((time.perf_counter() - started) * 1000)}

    def citation_chain(self, item_id):
        """An item's references and the works citing it (Semantic Scholar), the reader's own copies marked.

        None when the item is not in the library; {"found": False} when Semantic
        Scholar does not know it. Network errors propagate for the endpoint to explain.
        """
        from backend import desk
        from backend.external_api_utils import fetch_citation_chain

        citation = self.zlib.get_bibliographic([item_id]).get(str(item_id))
        if not citation:
            return None
        doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", citation.get("doi") or "", flags=re.I).strip()
        chain = fetch_citation_chain(doi=doi or None, title=None if doi else citation.get("title"))
        if chain is None:
            return {"found": False}
        dois, titles = self.zlib.get_doi_and_title_index()
        for relation in ("references", "cited_by"):
            chain[relation] = desk.mark_owned(chain[relation], dois, titles)
        owned = {e["owned_item_id"] for r in ("references", "cited_by") for e in chain[r] if e["owned_item_id"]}
        citations = self.zlib.get_bibliographic(owned) if owned else {}
        for relation in ("references", "cited_by"):
            for entry in chain[relation]:
                entry["citation"] = citations.get(entry["owned_item_id"]) if entry["owned_item_id"] else None
        return {"found": True, **chain}

    def _bibliographic(self, item_ids):
        """Zotero's own record of the items, or {} while its database cannot be read."""
        ids = list(dict.fromkeys(str(i) for i in item_ids if i))
        try:
            return self.zlib.get_bibliographic(ids) if ids else {}
        except Exception as e:
            logger.warning("Could not read citations from the Zotero database: %s", e)
            return {}

    @staticmethod
    def _author_label(row) -> str:
        """"Wen & Li" or "Lermen et al.", in the paper's own order: the index keeps surnames unordered."""
        creators = (row or {}).get("creators") or []
        names = [c["last"] for c in creators if c.get("role") == "author" and c.get("last")] or [c["last"] for c in creators if c.get("last")]
        if len(names) > 2:
            return f"{names[0]} et al."
        return " & ".join(names)

    @staticmethod
    def _with_zotero_links(citations, rows):
        """Copies of the citations with the Zotero item key and group id a link into Zotero needs.
        `rows` is Zotero's record of them (_bibliographic)."""
        out = []
        for c in citations:
            row = rows.get(c.get("item_id")) or {}
            key = c.get("item_key") or row.get("item_key") or ""
            # Zotero is usually locked while the reader is in it, so the index's group stands in. A chunk
            # from before the index kept the group has none: the link would select nothing, so no key.
            group = row["group_id"] if row else c.get("group_id") or None
            if not row and c.get("group_id") is None:
                key = ""
            out.append({**c, "item_key": key, "group_id": group})
        return out

    def _known_items(self, query):
        """Items the query names directly: DOI, ISBN, arXiv id, a title, or author and year."""
        from backend import desk

        hint = desk.detect_known_item(query)
        if not hint:
            return []
        z = self.zlib
        kind = hint["kind"]
        if kind == "doi":
            ids = [i for i, _ in z.find_items_by_field(("DOI", "url", "extra"), hint["doi"])]
        elif kind == "isbn":
            ids = [i for i, _ in z.find_items_by_field(("ISBN",), hint["isbn"], normalise=True)]
        elif kind == "arxiv":
            ids = [i for i, _ in z.find_items_by_field(("url", "extra", "DOI", "archiveID"), hint["arxiv"])]
        elif kind == "author_year":
            ids = z.find_items_by_creator_year(hint["authors"][0], hint["year"])
            others = [name.lower() for name in hint["authors"][1:]]
            if others and ids:
                creators = {i: c.get("creators", []) for i, c in z.get_bibliographic(ids).items()}
                ids = [
                    i for i in ids
                    if all(any(c["last"].lower().startswith(o) for c in creators.get(i, [])) for o in others)
                ]
        else:
            words = sorted(desk.title_words(hint["title"]), key=len, reverse=True)
            if not words or len(words[0]) < 4:
                return []
            threshold = 0.5 if hint.get("quoted") else desk.TITLE_MATCH_MIN
            scored = {}
            for item_id, title in z.find_items_by_field(("title", "shortTitle"), words[0], limit=200):
                score = desk.title_match_score(hint["title"], title)
                if score >= threshold:
                    scored[item_id] = max(score, scored.get(item_id, 0.0))
            ids = sorted(scored, key=scored.get, reverse=True)

        seen = []
        for item_id in ids:
            if item_id not in seen:
                seen.append(item_id)
        return [
            {"item_id": item_id, "kind": kind, "indexed": bool(self.chroma.item_exists(item_id))}
            for item_id in seen[: self.DESK_MAX_KNOWN_ITEMS]
        ]

    # The reranker score a passage needs for chat to answer from it: Search's "weak" cutoff (desk.BAND_CUTOFFS).
    # scripts/eval_turns.py sweeps it over labelled turns; move it on that evidence only.
    CHAT_FLOOR = -1.9
    NOT_COVERED = "Nothing in {scope} matched this closely enough to answer from. You can search wider, or ask it another way."
    NOTHING_WIDER = "A wider search found nothing more on this in your library."

    def _read_turn(self, query, topic, earlier, has_sources):
        """What kind of request a chat message is, and what to search for."""
        from backend import clerk_jobs

        data = clerk_jobs.read_turn_input(query, topic, earlier, has_sources)
        if data["rules"]["kind"] == "question":
            # `question` is what the rules fall back on; a message one of their patterns matched is not asked about.
            asked = {"message": data["message"], "topic": topic, "has_sources": has_sources}
            kind = self.chat_clerk.run(clerk_jobs.READ_KIND, asked).value
            if kind != "question":
                data["rules"] = turn.read(data["message"], topic, has_sources, kind=kind)
        if not topic:
            return data["rules"]  # a first turn names its own topic: no model call before the first search
        return self.chat_clerk.run(clerk_jobs.READ_TURN, data).value

    def chat(
        self,
        query,
        filter_item_ids=None,
        session_id=None,
        use_metadata_filters=False,
        manual_filters=None,
        use_rrf=True,
        max_sources=0,
    ):
        """
        Answer one chat turn from the library, keeping the conversation's notes.

        1. Load the conversation: its history, topic and the sources numbered so far
        2. READ the turn: its kind (question, overview, wider, sources) and what to search for
        3. RETRIEVE on the plan that kind asks for, then one step out along the graph
        4. GENERATE: this turn's passages with the earlier questions and answers
        
        Args:
            query: User's question (may be a follow-up with pronouns/context references)
            filter_item_ids: Optional list of Zotero item IDs to filter search
            session_id: Optional session ID for conversation continuity
            use_metadata_filters: Whether to extract metadata filters from query
            manual_filters: Manual metadata filters dict with keys:
                - year_min: int
                - year_max: int
                - tags: list of strings
                - collections: list of strings
            use_rrf: Accepted for older clients; retrieval is always RRF hybrid search.
            
        Returns:
            Dictionary with summary, citations, and snippets
        """
        # STEP 1: the conversation so far
        store = self.conversation_store
        conversation_history = []
        user_turns = 0
        if session_id:
            conversation_history = store.get_messages(session_id, provider_id=self.provider_manager.active_provider_id)
            user_turns = len([m for m in conversation_history if m.role == "user"])
        is_new_session = bool(session_id) and user_turns == 0
        prior_sources = store.cited_sources(session_id) if session_id else []
        seen_ids = list(dict.fromkeys(s["item_id"] for s in prior_sources if s.get("item_id")))

        # STEP 2: READ the turn: what kind of request it is, and what to search for (backend/turn.py)
        topic_so_far = store.topic(session_id) if user_turns else ""
        reading = self._read_turn(query, topic_so_far, [m.content for m in conversation_history if m.role == "user"], bool(seen_ids))
        kind, retrieval_query = reading["kind"], reading["topic"]
        task, lens = reading.get("task", "answer"), tuple(reading.get("lens") or ())
        # A question about the sources shown names some of them ("the second one", "Lipton's paper"): those are
        # searched, not every source of the conversation (backend/refer.py).
        pointed = (refer.resolve(query, store.last_sources(session_id), prior_sources) or []) \
            if kind == "sources" and session_id and not filter_item_ids else []
        pointed_sources = [s for s in prior_sources if s["id"] in pointed]
        which = refer.date_order(query) if len(pointed_sources) >= 2 else None
        if which:
            # The years are in the reference list: the app answers from them and the model is not asked. Asked which
            # of two papers was published first, it named the later one and called 2016 and 2017 the same year (2026-12-15).
            summary = refer.by_year(pointed_sources, which)
            store.append_message(session_id, "user", query)
            store.append_message(session_id, "assistant", summary)
            bib = self._bibliographic([s.get("item_id") for s in pointed_sources])
            return {
                "summary": summary,
                "from_app": True,
                "citations": self._with_zotero_links(pointed_sources, bib),
                "snippets": [],
                "generated_title": None,
                "reading": {"kind": kind, "topic": retrieval_query, "task": task, "lens": lens, **({"about": pointed} if pointed else {})},
            }
        # A request for a kind of passage ("their limitations") finds its papers by the subject alone: with the
        # lens words in the search, "limitations" brought the limitations section of unrelated papers (2026-12-14).
        searched_for = turn.subject(query, topic_so_far) if lens else retrieval_query
        logger.debug(f"CHAT TURN: query='{query[:80]}' kind={kind} task={task} lens={lens} search='{searched_for[:120]}'")

        # STEP 3: PLAN and RETRIEVE. The reader's own scope (attached items) comes before the turn's kind.
        new_attached = store.note_attached(session_id, filter_item_ids) if session_id and filter_item_ids else []
        # New to the conversation: not attached before and not already a source. On a first turn nothing is newer than the rest.
        new_attached = [i for i in new_attached if i not in seen_ids] if user_turns else []
        wider = kind == "wider" and not filter_item_ids
        broad = not filter_item_ids and kind in ("overview", "wider")
        db_filter, _extracted, item_where = self._build_filter(
            searched_for,
            filter_item_ids=filter_item_ids,
            use_metadata_filters=use_metadata_filters,
            manual_filters=manual_filters,
            provider_manager=self.provider_manager,
            exclude_item_ids=seen_ids if wider else None,  # a wider search that returned the same papers would not be one
        )

        # Get dynamic retrieval limits based on model's context window
        is_focused_query_prelim = db_filter is not None and not wider
        limits = self.get_retrieval_limits(is_focused=is_focused_query_prelim, max_sources_override=max_sources, broad=broad)

        # Manual filters are intentional, so only an auto-extracted filter falls back.
        fallback_where = item_where if (use_metadata_filters and not manual_filters) else db_filter
        # "Which of these is earliest" is about the sources discussed so far, not the whole
        # library: such a turn searches those first, and the library only when they hold nothing on it.
        prior_ids = ([s["item_id"] for s in pointed_sources if s.get("item_id")] or seen_ids) if kind == "sources" and not filter_item_ids else []
        where = db_filter
        if prior_ids:
            from backend.metadata_utils import merge_where_clauses
            where = merge_where_clauses({"item_id": {"$in": prior_ids}}, db_filter)
        def search(phrase):
            return self._search_and_rerank(
                phrase,
                where=where,
                k=limits["retrieval_k"],
                rerank_top_k=limits["rerank_top_k"],
                fallback_where=fallback_where,
                # Under a scope one item may be all there is to read.
                scoped_per_item=max(POOL_PER_ITEM, limits["max_total_snippets"]),
                per_item=2 if broad else None,
            )

        docs, metas, scores, fell_back = search(searched_for)
        among_prior = bool(prior_ids) and not fell_back

        # The graph, one step out: papers the top results cite, are cited by, or share a method or
        # dataset with. For a wider search the papers already used are starting points too.
        linked_ids = set()
        if not filter_item_ids and not among_prior:
            # An overview or a request for a kind of passage is searched by its topic words alone; when those find
            # nothing the whole message is searched once more: "Hi! I'm starting a lit review on cognitive effects of
            # AI writing tools. what does my library have?" lost "AI" and found nothing as "starting lit review
            # cognitive effects writing tools", then every later turn answered from that topic (2026-12-15).
            phrases = [searched_for] + ([turn.read(query, topic_so_far, kind="question")["topic"]] if kind == "overview" or lens else [])
            for phrase in dict.fromkeys(phrases):
                if phrase != searched_for:
                    docs, metas, scores, _ = search(phrase)
                docs, metas, scores, linked_ids = self._with_linked(
                    phrase, docs, metas, scores, exclude=seen_ids if wider else (),
                    also_seed=seen_ids[:10] if wider else (), manual_filters=manual_filters, extracted=_extracted)
                # Chat answers from what Search would list as a match. Below that a passage is the best of
                # nothing: given eight of them after a wider search, the model wrote connections that are
                # not there (2026-12-10). With none left the application says so itself (below).
                matched = [i for i, score in enumerate(scores) if score >= self.CHAT_FLOOR]
                if matched:
                    searched_for = phrase
                    break
            docs, metas, scores = ([xs[i] for i in matched] for xs in (docs, metas, scores))
            # A follow-up's own words match that section of any paper: "current limitations of the
            # research" brought a passage on measuring idea similarity into an answer about
            # de-anonymisation (2026-12-11). A paper new to the conversation must match its topic too.
            new = [i for i, m in enumerate(metas) if str(m.get("item_id")) not in seen_ids]
            if new and topic_so_far and not wider and not turn.carries_topic(query):
                from backend import spelling
                headed = [context_header(metas[i].get("title"), metas[i].get("authors"), metas[i].get("year"),
                                         metas[i].get("section", "")) + docs[i] for i in new]
                off_topic = {new[j] for j, score in rerank_passages(spelling.american(topic_so_far), headed) if score < self.CHAT_FLOOR}
                docs, metas, scores = ([x for i, x in enumerate(xs) if i not in off_topic] for xs in (docs, metas, scores))
            # A second opinion on the papers the reranker was not sure of: it lets a paper in on one shared word
            # ("shift weighting" of a Neural Turing Machine in an answer on distribution shift, 2026-12-14).
            docs, metas, scores = self._keep_sources(searched_for, docs, metas, scores)
        if lens:
            docs, metas = self._by_lens(searched_for, lens, docs, metas)

        # Detect focused queries and relax caps so deep single-document questions
        # get enough context. Two signals trigger focused mode:
        #   1. An active filter (user explicitly narrowed the library) — always go deeper
        #   2. Results naturally concentrated in ≤2 papers (semantically focused query)
        unique_papers = {meta.get("title") for meta in metas if meta.get("title")}
        is_focused_query = not broad and (is_focused_query_prelim or len(unique_papers) <= 2)

        # Recalculate limits if focus mode changed (rare but possible)
        if is_focused_query != is_focused_query_prelim:
            limits = self.get_retrieval_limits(is_focused=is_focused_query, max_sources_override=max_sources, broad=broad)

        max_snippets_per_paper = limits["max_snippets_per_paper"]
        max_total_snippets = limits["max_total_snippets"]
        if filter_item_ids and len(filter_item_ids) > 1:
            # Attached papers share the room: one long paper took 8 of 10 passages from two others (2026-12-10).
            max_snippets_per_paper = max(2, -(-max_total_snippets // len(filter_item_ids)))

        # Every paper gets its best passage before any gets a second: an overview should reach the papers
        # there are, and two newly attached papers were otherwise outranked by the ones already discussed
        # (2026-12-10 session). The newly attached go first, with the room for further passages. On every turn
        # since 2026-12-15: the paper a question names took most of the six places, and the papers that cite
        # it, ranked just below, were cut (multi-hop questions: every answering paper sent on 9 of 40, now 18;
        # labelled turns: a paper that answers the turn found on 0.899, now 0.922).
        first, rest, had = [], [], set()
        for pair in zip(docs, metas):
            item = str(pair[1].get("item_id"))
            (rest if item in had else first).append(pair)
            had.add(item)
        old = lambda pair: str(pair[1].get("item_id")) not in new_attached
        spread = sorted(first, key=old) + sorted(rest, key=old)
        docs, metas = [d for d, _ in spread], [m for _, m in spread]

        # Build snippets; citation numbers hold for the whole session so [N] names one source throughout.
        snippets = []
        turn_numbers = OrderedDict()  # without a session, numbers live for this turn only

        def cite(key, meta):
            if session_id:
                return store.cite(session_id, key, meta)
            if key not in turn_numbers:
                turn_numbers[key] = {"id": len(turn_numbers) + 1, **meta}
            return turn_numbers[key]["id"]

        bib = self._bibliographic([s.get("item_id") for s in prior_sources] + [m.get("item_id") for m in metas])
        paper_snippet_count = {}
        used = []  # the metadata of each snippet, in step with `snippets`
        room, held = self._passage_room(), 0  # passages that do not fit are left out, the first always kept

        for doc, meta in zip(docs, metas):
            title = meta.get("title") or "Untitled"
            year = meta.get("year") or ""
            item_id = str(meta.get("item_id") or "")
            authors = self._author_label(bib.get(item_id)) or meta.get("authors") or ""
            pdf_path = meta.get("pdf_path") or ""
            page = meta.get("page")
            key = (title, year, pdf_path)

            paper_id = f"{title}_{year}"
            if paper_snippet_count.get(paper_id, 0) >= max_snippets_per_paper:
                continue
            if snippets and held + len(doc or "") > room:
                break

            paper_snippet_count[paper_id] = paper_snippet_count.get(paper_id, 0) + 1

            cid = cite(key, {"title": title, "year": year, "authors": authors, "pdf_path": pdf_path, "item_id": item_id,
                              "item_key": meta.get("item_key") or "", "group_id": meta.get("group_id")})
            snippet = {
                "citation_id": cid,
                "snippet": doc or "",
                "title": title,
                "year": year,
                "authors": authors,
                "pdf_path": pdf_path,
                "page": page,
            }
            if item_id in new_attached:
                snippet["new"] = True
            if item_id in linked_ids:
                snippet["via"] = "graph"
            snippets.append(snippet)
            used.append(meta)
            held += len(doc or "")

            if len(snippets) >= max_total_snippets:
                break

        self._widen(snippets, used)
        all_sources = store.cited_sources(session_id) if session_id else list(turn_numbers.values())
        turn_ids = {s["citation_id"] for s in snippets}
        if session_id and snippets:
            store.set_last_sources(session_id, turn_ids)

        # STEP 4: BUILD MESSAGES. Every turn gets the same shape: question, this turn's
        # passages, a key to earlier-cited sources, and where the passages came from.
        note = ""
        if filter_item_ids:
            n = len(filter_item_ids)
            scope = "the one item you chose" if n == 1 else f"the {n} items you chose"
            if any(s.get("new") for s in snippets):
                note = "Sources marked (new) were just added by the researcher."
        elif among_prior:
            scope = "the sources discussed so far in this conversation"
        elif wider:
            scope = "the part of your library not used so far in this conversation"
        elif manual_filters or (use_metadata_filters and _extracted):
            scope = "the part of your library matching your filters"
        else:
            scope = "your whole library"

        # Under attached papers the floor is not applied, so the model is told when no passage reached it (2026-12-14:
        # sourdough fermentation was answered from general knowledge, citing three papers on de-anonymisation).
        unmatched = bool(filter_item_ids) and not any(score >= self.CHAT_FLOOR for score in scores)

        def turn_message(earlier_questions=None):
            return AcademicPrompts.build_turn_message(
                query, snippets, scope, earlier_sources=[s for s in all_sources if s["id"] not in turn_ids],
                searched="" if searched_for == " ".join(query.split()) else searched_for, note=note,
                earlier_questions=earlier_questions, task="wider" if wider else task, lens=lens, unmatched=unmatched, about=pointed,
            )

        user_message = turn_message()
        logger.debug(f"MESSAGE CONSTRUCTION: is_new_session={is_new_session}, snippets={len(snippets)}, scope={scope}")

        if session_id:
            # The last exchange goes as the plain question and its answer, older turns as their questions
            # only, and passages travel only with this turn (ConversationStore.context_for_turn).
            messages, earlier_questions = store.context_for_turn(
                conversation_history, max_chars=max(0, self._get_context_char_budget() - len(user_message)))
            if earlier_questions:
                user_message = turn_message(earlier_questions)
            messages.append(Message(role="user", content=user_message))
            store.append_message(session_id, "user", query)
            # A question about the sources names them, not a topic: "which of the papers is about
            # tool-integrated agents?" was the topic of the turns after it (labelled turns, 2026-12-10).
            if is_new_session or (kind != "sources" and turn.carries_topic(query)):
                store.set_topic(session_id, turn.bare(searched_for))
        else:
            messages = [Message(role="system", content=AcademicPrompts.get_system_prompt()), Message(role="user", content=user_message)]

        if not snippets:
            # Nothing to answer from, so the application says so and the model is not asked: told to
            # abstain, 7-8B models did so about one time in ten and invented an answer for the rest
            # (research_notes, conversational_rag_small_models.md).
            summary = self.NOTHING_WIDER if wider else self.NOT_COVERED.format(scope=scope)
            if session_id:
                store.append_message(session_id, "assistant", summary)
            return {
                "summary": summary,
                "from_app": True,  # no model wrote it: the window labels it so, and keeps the label with the saved message
                "citations": [],
                "snippets": [],
                "generated_title": self.generate_session_title(query, summary) if session_id and is_new_session else None,
                "reading": {"kind": kind, "topic": retrieval_query, "task": task, "lens": lens, **({"about": pointed} if pointed else {})},
            }

        # STEP 5: GENERATE answer using LLM
        gen_params = AcademicGenerationParams.get_params("standard")
        
        logger.debug(f"\nLLM GENERATION: Calling provider with temp={gen_params['temperature']}")
        
        reasoning_content = None
        
        try:
            response = self.provider_manager.chat(
                messages=messages,
                temperature=gen_params["temperature"],
                max_tokens=gen_params["max_tokens"],
                top_p=gen_params["top_p"],
                top_k=gen_params["top_k"],
            )
            raw_content = response.content
            
            # Extract <think>...</think> content if present
            think_pattern = r'<think>(.*?)</think>'
            think_matches = re.findall(think_pattern, raw_content, re.DOTALL)
            
            if think_matches:
                # Extract the thinking content
                reasoning_content = '\n\n'.join(think_matches).strip()
                # Remove the <think> tags from the main response
                summary = re.sub(think_pattern, '', raw_content, flags=re.DOTALL).strip()
                logger.debug(f"\nEXTRACTED REASONING: ({len(reasoning_content)} chars)")
                logger.debug(f"   First 200 chars: {reasoning_content[:200].replace(chr(10), ' ')}...")
            else:
                summary = raw_content
            # Author-year mentions get their number, numbers that name no source go (backend/citation_repair.py).
            summary = repair_citations(summary, all_sources)
            
            logger.debug(f"\nLLM RESPONSE received ({len(summary)} chars)")
            logger.debug(f"   First 200 chars: {summary[:200].replace(chr(10), ' ')}...")
            
            # Validate response for common failure patterns
            is_valid, issues = ResponseValidator.validate_chat_response(
                response, 
                self.provider_manager.active_provider_id
            )
            
            if not is_valid:
                logger.warning(
                    f"Provider {self.provider_manager.active_provider_id} failed validation: {issues}"
                )
                logger.debug(f"\nWARNING: Response validation failed with {len(issues)} issues:")
                for issue in issues:
                    logger.debug(f"   - {issue}")
                
                # Log specific patterns for debugging
                if "Meta-response detected" in issues:
                    logger.warning(
                        f"Meta-response detected for provider {self.provider_manager.active_provider_id}. "
                        "Instructions may have been embedded in user message."
                    )
                    logger.debug("    This indicates instructions were embedded in the user message.")
                    logger.debug("    The model acknowledged instructions instead of answering.")
                
                if "Raw citations detected" in issues:
                    logger.warning(
                        f"Raw citations detected for provider {self.provider_manager.active_provider_id}. "
                        "Web search may have been activated instead of using provided context."
                    )
                    logger.debug("    Perplexity returned search results instead of answer.")
                    logger.debug("    This may indicate web search mode was activated instead of using provided context.")
                    logger.debug("    Consider switching to a different model provider for RAG over private documents.")
            
            # Save assistant response to conversation history
            if session_id:
                self.conversation_store.append_message(session_id, "assistant", summary)
        except ProviderRateLimitError as e:
            # Specific handling for rate limit errors
            logger.debug(f"\n{'='*80}")
            logger.debug(f"RATE LIMIT ERROR")
            logger.debug(f"{'='*80}")
            logger.debug(f"Provider: {self.provider_manager.active_provider_id}")
            logger.error(f"Error message: {str(e)}")
            logger.debug(f"{'='*80}\n")
            
            # Return user-friendly error message
            provider_name = self.provider_manager.active_provider_id.title()
            summary = (
                f"{provider_name} Rate Limit Exceeded\n\n"
                f"Your {provider_name} API account has exceeded its quota. "
                f"Please check your billing and plan details:\n\n"
                f"• OpenAI: https://platform.openai.com/account/billing\n"
                f"• Anthropic: https://console.anthropic.com/settings/plans\n"
                f"• Google: https://console.cloud.google.com/billing\n\n"
                f"You can switch to a different provider in Settings or add credits to your account."
            )
        except ProviderAuthenticationError as e:
            # Specific handling for authentication errors
            logger.debug(f"\n{'='*80}")
            logger.debug(f"AUTHENTICATION ERROR")
            logger.debug(f"{'='*80}")
            logger.debug(f"Provider: {self.provider_manager.active_provider_id}")
            logger.error(f"Error message: {str(e)}")
            logger.debug(f"{'='*80}\n")
            
            provider_name = self.provider_manager.active_provider_id.title()
            summary = (
                f"{provider_name} Authentication Failed\n\n"
                f"Your API key appears to be invalid or has expired. "
                f"Please check your API key in Settings and ensure it's correct."
            )
        except ProviderContextError as e:
            # Specific handling for context length errors
            logger.debug(f"\n{'='*80}")
            logger.debug(f"CONTEXT LENGTH ERROR")
            logger.debug(f"{'='*80}")
            logger.debug(f"Provider: {self.provider_manager.active_provider_id}")
            logger.debug(f"Model: {self.provider_manager.get_active_model()}")
            logger.error(f"Error message: {str(e)}")
            logger.debug(f"{'='*80}\n")
            
            model_name = self.provider_manager.get_active_model()
            # Read the length again next turn: LM Studio may have been reloaded with a longer context since
            self.__dict__.get("_context_lengths", {}).pop(
                (self.provider_manager.active_provider_id, model_name), None)
            advice = (" In LM Studio, reload the model with a longer context length (8,192 tokens or more), then ask again."
                      if self.provider_manager.active_provider_id == "lmstudio"
                      else " Start a new chat, or choose a model that reads more at once.")
            summary = (
                f"Context Too Long\n\n"
                f"This question and its passages are longer than {model_name} can read at once.{advice}"
            )
        except Exception as e:
            logger.debug(f"\n{'='*80}")
            logger.debug(f"LLM GENERATION ERROR")
            logger.debug(f"{'='*80}")
            logger.error(f"Error type: {type(e).__name__}")
            logger.error(f"Error message: {str(e)}")
            import traceback
            logger.debug(f"Traceback:\n{traceback.format_exc()}")
            logger.debug(f"{'='*80}\n")
            
            # Return helpful error message instead of snippet fallback
            provider_name = self.provider_manager.active_provider_id.title()
            model_name = self.provider_manager.get_active_model()
            error_type = type(e).__name__
            summary = (
                f"Model Response Failed\n\n"
                f"The {provider_name} model ({model_name}) encountered an error and could not generate a response.\n\n"
                f"**Error Type**: {error_type}\n\n"
                f"**What to try**:\n"
                f"• Switch to a different model or provider in Settings\n"
                f"• Check your API key and account status\n"
                f"• Try rephrasing your question\n"
                f"• Start a new chat session if the conversation is very long\n\n"
                f"*Error details: {str(e)[:200]}*"
            )

        # The sources the answer can be checked against: this turn's passages, and any
        # earlier source the answer cites by number.
        summary = AcademicPrompts.normalise_citations(summary)
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", summary)}
        citations = [src for src in all_sources if src["id"] in turn_ids or src["id"] in cited]
        citations = self._with_zotero_links(citations, bib)

        # STEP 6: Generate session title for new sessions
        generated_title = None
        if session_id and is_new_session:
            generated_title = self.generate_session_title(query, summary)
            logger.debug(f"Generated session title: {generated_title}")

        logger.debug("\n" + "="*80)
        logger.debug(f"CHAT TURN COMPLETE")
        logger.debug(f"   Citations: {len(citations)}, Snippets: {len(snippets)}")
        logger.debug(f"   Reasoning: {'Yes' if reasoning_content else 'No'}")
        logger.debug("="*80 + "\n")

        result = {
            "summary": summary,
            "citations": citations,
            "snippets": snippets,
            "generated_title": generated_title,
            "reading": {"kind": kind, "topic": retrieval_query, "task": task, "lens": lens, **({"about": pointed} if pointed else {})},
        }
        
        # Add reasoning field only if present
        if reasoning_content:
            result["reasoning"] = reasoning_content
        
        return result
    
    def generate_session_title(self, user_question: str, assistant_response: str) -> str:
        """
        Generate a concise title for a chat session based on the first interaction.
        
        Uses optimized parameters for short, focused title generation.
        
        Args:
            user_question: The user's first question
            assistant_response: The assistant's first response
            
        Returns:
            A concise title (3-8 words) summarizing the session topic
        """
        try:
            logger.debug(f"Generating title for question: {user_question[:100]}")
            
            # Use academic prompt template for title generation
            prompt = AcademicPrompts.build_session_title_prompt(
                user_question=user_question,
                assistant_response=assistant_response
            )
            
            # Use title-specific generation parameters
            title_params = AcademicGenerationParams.get_params("title")
            
            messages = [Message(role="user", content=prompt)]
            response = self.provider_manager.chat(
                messages=messages,
                temperature=title_params["temperature"],      # 0.7 for creativity
                max_tokens=title_params["max_tokens"],        # 30 for brevity
                top_p=title_params["top_p"],
                top_k=title_params["top_k"],
            )
            
            # Clean up the generated title
            title = response.content.strip()
            logger.debug(f"Raw title from LLM: '{title}'")
            # Remove quotes if present
            title = title.strip('"').strip("'")
            # Limit length
            if len(title) > 80:
                title = title[:77] + "..."
            
            logger.debug(f"Cleaned title: '{title}'")
            return title if title else user_question[:50]
        except Exception as e:
            logger.debug(f"Title generation error: {e}")
            import traceback
            traceback.print_exc()
            # Fallback to first few words of question
            return user_question[:50]


