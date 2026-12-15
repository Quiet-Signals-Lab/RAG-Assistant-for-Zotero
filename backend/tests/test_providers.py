"""
Provider consistency tests for RAG Assistant for Zotero.

Tests that all providers handle the same queries consistently and pass validation.
"""

import pytest
from backend.model_providers.base import (
    Message, 
    ChatResponse,
    ResponseValidator,
    MessageAdapter,
    ParameterMapper
)


class TestMessageAdapter:
    """Test MessageAdapter formats messages correctly for each provider."""
    
    def test_to_openai(self):
        """Test OpenAI format conversion."""
        messages = [
            Message(role="system", content="You are helpful."),
            Message(role="user", content="Hello"),
            Message(role="assistant", content="Hi there!")
        ]
        
        result = MessageAdapter.to_openai(messages)
        
        assert len(result) == 3
        assert result[0]["role"] == "system"
        assert result[0]["content"] == "You are helpful."
        assert result[1]["role"] == "user"
        assert result[2]["role"] == "assistant"
    
    def test_to_anthropic(self):
        """Test Anthropic format separates system message."""
        messages = [
            Message(role="system", content="You are helpful."),
            Message(role="user", content="Hello"),
            Message(role="assistant", content="Hi there!")
        ]
        
        system, conversation = MessageAdapter.to_anthropic(messages)
        
        assert system == "You are helpful."
        assert len(conversation) == 2
        assert conversation[0]["role"] == "user"
        assert conversation[1]["role"] == "assistant"
    
    def test_to_gemini(self):
        """Test Gemini format uses 'model' role and system_instruction."""
        messages = [
            Message(role="system", content="You are helpful."),
            Message(role="user", content="Hello"),
            Message(role="assistant", content="Hi there!")
        ]
        
        system_inst, history = MessageAdapter.to_gemini(messages)
        
        assert system_inst == "You are helpful."
        assert len(history) == 2
        assert history[0]["role"] == "user"
        assert history[1]["role"] == "model"  # Not 'assistant'
        assert "parts" in history[0]


class TestParameterMapper:
    """Test ParameterMapper translates parameters correctly."""
    
    def test_ollama_params(self):
        """Test Ollama parameter mapping."""
        params = {
            "temperature": 0.7,
            "top_p": 0.9,
            "top_k": 50,
            "repetition_penalty": 1.1
        }
        
        mapped = ParameterMapper.map_params(params, "ollama")
        
        assert "temperature" in mapped
        assert "top_p" in mapped
        assert "top_k" in mapped
        assert "repeat_penalty" in mapped  # Maps from repetition_penalty to repeat_penalty
        assert mapped["repeat_penalty"] == 1.1
    
    def test_openai_params(self):
        """Test OpenAI parameter mapping."""
        params = {
            "temperature": 0.7,
            "top_p": 0.9,
            "repetition_penalty": 1.1
        }
        
        mapped = ParameterMapper.map_params(params, "openai")
        
        assert "temperature" in mapped
        assert "top_p" in mapped
        assert "frequency_penalty" in mapped  # Mapped from repetition_penalty
        assert "top_k" not in mapped  # OpenAI doesn't support top_k
    
    def test_anthropic_params(self):
        """Test Anthropic parameter mapping."""
        params = {
            "temperature": 0.7,
            "top_p": 0.9,
            "top_k": 50,
            "repetition_penalty": 1.1
        }
        
        mapped = ParameterMapper.map_params(params, "anthropic")
        
        assert "temperature" in mapped
        assert "top_p" in mapped
        assert "top_k" in mapped
        assert "repetition_penalty" not in mapped  # Not supported
    
    def test_unmapped_params_preserved(self):
        """Test that unmapped parameters are preserved."""
        params = {
            "temperature": 0.7,
            "custom_param": "value"
        }
        
        mapped = ParameterMapper.map_params(params, "openai")
        
        assert "temperature" in mapped
        assert "custom_param" in mapped  # Should be preserved


class TestResponseValidator:
    """Test ResponseValidator detects common failure patterns."""
    
    def test_valid_response(self):
        """Test that valid responses pass validation."""
        response = ChatResponse(
            content="Here is a comprehensive answer based on the sources provided [1].",
            model="test-model",
            usage=None
        )
        
        is_valid, issues = ResponseValidator.validate_chat_response(response, "openai")
        
        assert is_valid
        assert len(issues) == 0
    
    def test_meta_response_detection(self):
        """Test detection of meta-responses."""
        response = ChatResponse(
            content="I'm ready to help you with your questions about the Zotero library.",
            model="test-model",
            usage=None
        )
        
        is_valid, issues = ResponseValidator.validate_chat_response(response, "openai")
        
        assert not is_valid
        assert any("Meta-response" in issue for issue in issues)
    
    def test_empty_response_detection(self):
        """Test detection of empty or very short responses."""
        response = ChatResponse(
            content="Yes.",
            model="test-model",
            usage=None
        )
        
        is_valid, issues = ResponseValidator.validate_chat_response(response, "openai")
        
        assert not is_valid
        assert any("too short" in issue.lower() for issue in issues)

    def test_error_message_detection(self):
        """Test detection of error messages in response content."""
        response = ChatResponse(
            content="Error: Failed to process your request due to insufficient context.",
            model="test-model",
            usage=None
        )
        
        is_valid, issues = ResponseValidator.validate_chat_response(response, "openai")
        
        assert not is_valid
        assert any("Error message" in issue for issue in issues)


# Integration test markers
@pytest.mark.integration
@pytest.mark.skipif(True, reason="Requires API credentials and running backend")
class TestProviderIntegration:
    """
    Integration tests for provider consistency.
    
    These tests require:
    - Valid API credentials for each provider
    - Running Ollama instance (for local tests)
    - Actual Zotero library with indexed documents
    
    Mark with @pytest.mark.integration to skip by default.
    Run with: pytest -m integration backend/tests/test_providers.py -v
    """
    
    FIXED_QUERY = "Summarize distribution shifts from my Zotero library"
    PROVIDERS = ["ollama", "openai", "anthropic", "google", "mistral", "groq", "openrouter"]
    
    @pytest.mark.parametrize("provider_id", PROVIDERS)
    def test_provider_consistency(self, provider_id):
        """Test that each provider returns valid, consistent responses."""
        pytest.skip("Integration test - requires setup")
        # Implementation would go here when integration testing is set up
        # from backend.interface import ZoteroChatbot
        # chatbot = ZoteroChatbot(...)
        # result = chatbot.chat(self.FIXED_QUERY)
        # assert result["summary"]
        # response = ChatResponse(content=result["summary"], model=provider_id, usage=None)
        # is_valid, _ = ResponseValidator.validate_chat_response(response, provider_id)
        # assert is_valid, f"{provider_id} failed validation"


if __name__ == "__main__":
    # Run basic tests
    pytest.main([__file__, "-v", "-m", "not integration"])


def test_no_chosen_model_uses_the_first_installed_on_a_local_server():
    """Ollama's nominal default is not what a user pulled; the first installed model is."""
    from unittest.mock import Mock
    from backend.model_providers import ProviderManager
    manager = ProviderManager(active_provider_id="ollama", active_model=None, credentials={})
    provider = Mock(id="ollama", requires_api_key=False, default_model="llama3.2")
    provider.list_models.return_value = [Mock(id="gemma3:4b"), Mock(id="llama3.2:3b")]
    manager.get_active_provider = lambda: provider
    assert manager.get_active_model() == "gemma3:4b"
    assert manager.get_active_model() == "gemma3:4b" and provider.list_models.call_count == 1, "listing is cached"
    manager.__dict__.pop("_installed_cache")
    provider.list_models.return_value = []
    assert manager.get_active_model() == "", "a server with nothing installed means no model"
    manager.__dict__.pop("_installed_cache")
    provider.list_models.side_effect = ConnectionError("down")
    assert manager.get_active_model() == "llama3.2", "a server that cannot be asked keeps the nominal default"
    manager.active_model = "qwen3:4b"
    assert manager.get_active_model() == "qwen3:4b"


def test_chat_sends_the_resolved_model_not_the_nominal_default():
    from unittest.mock import Mock
    from backend.model_providers import ProviderManager, Message
    import backend.model_providers as mp
    manager = ProviderManager(active_provider_id="ollama", active_model=None, credentials={})
    provider = Mock(id="ollama", label="Ollama (Local)", requires_api_key=False, default_model="llama3.2")
    provider.list_models.return_value = [Mock(id="gemma3:4b")]
    manager.get_active_provider = lambda: provider
    original = mp.get_provider
    mp.get_provider = lambda pid: provider
    try:
        manager.chat(messages=[Message(role="user", content="hi")])
        assert provider.chat.call_args.kwargs["model"] == "gemma3:4b"
    finally:
        mp.get_provider = original


def test_cloud_providers_keep_one_client_per_credentials():
    from backend.model_providers import get_provider
    provider = get_provider("openai")
    a = provider._get_client({"api_key": "k1"})
    assert provider._get_client({"api_key": "k1"}) is a
    assert provider._get_client({"api_key": "k2"}) is not a
    assert get_provider("lmstudio")._get_client({}) is get_provider("lmstudio")._get_client({})


def _chat_args(provider_id, model="qwen3:8b", **kwargs):
    """What a provider's chat() sends: the Ollama JSON payload, or the LM Studio create() arguments."""
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    from backend.model_providers import get_provider, Message
    messages = [Message(role="user", content="hi")]
    if provider_id == "ollama":
        with patch("backend.model_providers.ollama.requests.post") as post:
            post.return_value.json.return_value = {"message": {"content": "ok"}}
            get_provider("ollama").chat({}, model, messages, **kwargs)
        return post.call_args.kwargs["json"]
    provider = get_provider("lmstudio")
    client = Mock()
    message = SimpleNamespace(content="ok", model_extra=None)
    client.chat.completions.create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=message)])
    with patch.object(provider, "_get_client", return_value=client):
        provider.chat({}, model, messages, **kwargs)
    return client.chat.completions.create.call_args.kwargs


def test_ollama_is_told_the_window_and_not_to_think_and_has_no_repetition_penalty():
    from backend.model_providers.ollama import NUM_CTX
    from backend.academic_prompts import AcademicGenerationParams
    payload = _chat_args("ollama", **AcademicGenerationParams.get_params("standard"))
    assert payload["think"] is False and payload["options"]["num_ctx"] == NUM_CTX
    assert payload["options"]["repeat_penalty"] == 1.0
    assert _chat_args("ollama", repetition_penalty=1.1)["options"]["repeat_penalty"] == 1.1
    assert _chat_args("ollama", response_schema={"type": "object"})["options"]["num_ctx"] == NUM_CTX


def test_ollama_models_report_the_window_the_app_asks_for():
    from unittest.mock import patch
    from backend.model_providers import get_provider
    from backend.model_providers.ollama import NUM_CTX
    with patch("backend.model_providers.ollama.requests.get") as get:
        get.return_value.json.return_value = {"models": [{"name": "qwen3:8b"}]}
        assert [m.context_length for m in get_provider("ollama").list_models({})] == [NUM_CTX]


@pytest.mark.parametrize("model, hybrid", [
    ("qwen/qwen3-8b", True), ("qwen3:4b", True), ("Qwen3-1.7B", True), ("qwen3-30b-a3b", True),
    ("qwen3.5-9b", False), ("qwen3.6:27b", False), ("qwen3-4b-instruct-2507", False), ("qwen2.5:7b", False), ("llama3.2", False),
])
def test_only_hybrid_qwen3_models_are_matched(model, hybrid):
    from backend.model_providers.base import is_hybrid_qwen3
    assert is_hybrid_qwen3(model) is hybrid


def test_lm_studio_switches_thinking_off_for_hybrid_qwen3_and_sends_no_frequency_penalty():
    from backend.academic_prompts import AcademicGenerationParams
    args = _chat_args("lmstudio", "qwen/qwen3-8b", **AcademicGenerationParams.get_params("standard"))
    assert args["reasoning_effort"] == "none" and args["frequency_penalty"] == 0.0
    assert "reasoning_effort" not in _chat_args("lmstudio", "mistralai/mistral-nemo-instruct-2407")
    assert _chat_args("lmstudio", repetition_penalty=0.2)["frequency_penalty"] == 0.2


def test_an_empty_reply_with_reasoning_is_warned_about(caplog):
    from backend.model_providers.base import warn_if_thinking
    warn_if_thinking("qwen3:8b", "", "Okay, the user wants")
    warn_if_thinking("qwen3:8b", "An answer", "Okay, the user wants")
    warn_if_thinking("qwen3:8b", "", None)
    assert [r.levelname for r in caplog.records] == ["WARNING"]
