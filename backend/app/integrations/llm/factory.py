from app.core.config import Settings
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.gemini_provider import GeminiLLMProvider
from app.integrations.llm.mock_provider import MockLLMProvider


def build_llm_provider(settings: Settings) -> LLMProvider:
    """Instantiate the configured LLM provider."""
    if settings.llm_mode == "gemini":
        return GeminiLLMProvider(api_key=settings.gemini_api_key, model=settings.gemini_model)
    return MockLLMProvider()
