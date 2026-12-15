"""
Conversation Store for managing stateful chat sessions.

Provides in-memory storage of conversation histories with support for:
- Multi-turn conversation tracking
- What of a conversation the model is sent again
- Session lifecycle management
"""

from collections import OrderedDict
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field
from backend.model_providers import Message
from backend.academic_prompts import AcademicPrompts
import logging

logger = logging.getLogger(__name__)


@dataclass
class ConversationHistory:
    """Represents a chat session's conversation history."""
    session_id: str
    messages: List[Message]
    system_prompt: Optional[str] = None
    # source key -> {id, title, year, authors, pdf_path}; a number names one source for the whole session
    sources: "OrderedDict[Tuple, Dict]" = field(default_factory=OrderedDict)
    topic: str = ""  # what the conversation is about: the last message that named a topic of its own
    attached: set = field(default_factory=set)  # item ids the reader has attached so far
    last_sources: List[int] = field(default_factory=list)  # numbers of the sources the most recent answer had passages from


class ConversationStore:
    """
    In-memory storage for conversation histories across chat sessions.
    
    Each session maintains its own message list with roles: system, user, assistant.
    Designed for easy migration to persistent storage (database/files) later.
    """
    
    MAX_SESSIONS = 200  # oldest sessions are forgotten first; the UI keeps its own copy on disk

    def __init__(self):
        # Maps session_id -> ConversationHistory
        self._sessions: Dict[str, ConversationHistory] = {}
        
        # Default system prompt (can be overridden per session)
        self.default_system_prompt = AcademicPrompts.get_system_prompt()
    
    def get_messages(self, session_id: str, provider_id: Optional[str] = None) -> List[Message]:
        """
        Retrieve the message history for a session.
        
        Args:
            session_id: Unique session identifier
            provider_id: Optional provider ID for provider-specific prompt customization
            
        Returns:
            List of messages in chronological order, including system prompt
        """
        if session_id not in self._sessions:
            while len(self._sessions) >= self.MAX_SESSIONS:  # the store lives as long as the process
                del self._sessions[next(iter(self._sessions))]
            # Get provider-specific system prompt if available
            system_prompt = AcademicPrompts.get_system_prompt(provider_id)
            
            # Initialize new session with system prompt
            self._sessions[session_id] = ConversationHistory(
                session_id=session_id,
                messages=[Message(role="system", content=system_prompt)],
                system_prompt=system_prompt
            )
        
        return self._sessions[session_id].messages.copy()
    
    def append_message(self, session_id: str, role: str, content: str) -> None:
        """
        Add a new message to the session history.
        
        Args:
            session_id: Unique session identifier
            role: Message role ("user" or "assistant")
            content: Message content
        """
        # Ensure session exists
        if session_id not in self._sessions:
            self.get_messages(session_id)  # Initialize with system prompt
        
        message = Message(role=role, content=content)
        self._sessions[session_id].messages.append(message)
    
    def cite(self, session_id: str, key: Tuple, meta: Dict) -> int:
        """The citation number this source has in the session: the one it was given, else the next."""
        if session_id not in self._sessions:
            self.get_messages(session_id)
        sources = self._sessions[session_id].sources
        if key not in sources:
            sources[key] = {"id": len(sources) + 1, **meta}
        return sources[key]["id"]

    def cited_sources(self, session_id: str) -> List[Dict]:
        """Every source numbered in the session so far, in number order."""
        if session_id not in self._sessions:
            return []
        return list(self._sessions[session_id].sources.values())

    def set_last_sources(self, session_id: str, ids) -> None:
        if session_id in self._sessions:
            self._sessions[session_id].last_sources = sorted(set(ids))

    def last_sources(self, session_id: str) -> List[Dict]:
        """The sources the most recent answer had passages from, in number order; what "the second one" counts over."""
        if session_id not in self._sessions:
            return []
        session = self._sessions[session_id]
        return [s for s in session.sources.values() if s["id"] in session.last_sources]

    def topic(self, session_id: str) -> str:
        """What the conversation is about; for one restored after a restart, its first question."""
        session = self._sessions.get(session_id)
        if session is None:
            return ""
        return session.topic or next((m.content for m in session.messages if m.role == "user"), "")

    def set_topic(self, session_id: str, topic: str) -> None:
        if session_id in self._sessions:
            self._sessions[session_id].topic = topic

    def note_attached(self, session_id: str, item_ids) -> List[str]:
        """Record the attached items and return the ones attached for the first time in this session."""
        if session_id not in self._sessions:
            self.get_messages(session_id)
        seen = self._sessions[session_id].attached
        new = [i for i in dict.fromkeys(str(i) for i in item_ids) if i not in seen]
        seen.update(new)
        return new

    def clear_session(self, session_id: str) -> None:
        """
        Clear all messages from a session.
        
        Args:
            session_id: Unique session identifier
        """
        if session_id in self._sessions:
            del self._sessions[session_id]
    
    def session_exists(self, session_id: str) -> bool:
        """Check if a session exists and has messages."""
        return session_id in self._sessions and len(self._sessions[session_id].messages) > 0
    
    def get_session_count(self) -> int:
        """Get the total number of active sessions."""
        return len(self._sessions)
    
    EARLIER_QUESTIONS = 5

    def context_for_turn(self, messages: List[Message], max_chars: int) -> Tuple[List[Message], List[str]]:
        """What the model is sent before the current turn, and the reader's older questions.

        The first is the system prompt and the last exchange: a clarifying question usually refers to
        the answer before it. Older answers are not sent again: a small model copied from them
        instead of answering the new question (2026-12-10 session), and user-turn-only histories
        matched full ones for 4-8B models (research_notes, conversational_rag_small_models.md).
        A question that got no answer counts as an older question; an exchange too long for
        `max_chars` goes, and its question joins them.
        """
        system = [m for m in messages[:1] if m.role == "system"]
        turns = messages[len(system):]
        last = next((i for i in range(len(turns) - 1, 0, -1)
                     if turns[i].role == "assistant" and turns[i - 1].role == "user"), None)
        if last is not None and sum(len(m.content) for m in system + turns[last - 1:last + 1]) > max_chars:
            last = None
        exchange = turns[last - 1:last + 1] if last is not None else []
        earlier = [m.content for i, m in enumerate(turns) if m.role == "user" and (last is None or i != last - 1)]
        return system + exchange, earlier[-self.EARLIER_QUESTIONS:]

    def get_session_info(self, session_id: str) -> Optional[Dict]:
        """
        Get metadata about a session.
        
        Returns:
            Dictionary with session stats or None if session doesn't exist
        """
        if session_id not in self._sessions:
            return None
        
        history = self._sessions[session_id]
        messages = history.messages
        
        user_msgs = [m for m in messages if m.role == "user"]
        assistant_msgs = [m for m in messages if m.role == "assistant"]
        total_chars = sum(len(m.content) for m in messages)
        
        return {
            "session_id": session_id,
            "total_messages": len(messages),
            "user_messages": len(user_msgs),
            "assistant_messages": len(assistant_msgs),
            "total_characters": total_chars,
            "has_system_prompt": any(m.role == "system" for m in messages)
        }
