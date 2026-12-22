from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.fallback import FallbackChainLLMProvider
from app.integrations.llm.gemini_provider import GeminiLLMProvider
from app.integrations.llm.mock_provider import MockLLMProvider
from app.integrations.llm.openai_provider import OpenAILLMProvider

logger = get_logger(__name__)


def _build_single_provider(name: str, settings: Settings) -> LLMProvider:
    if name == "gemini":
        return GeminiLLMProvider(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            rate_limit_wait_seconds=settings.gemini_rate_limit_wait_seconds,
            rate_limit_max_retries=settings.gemini_rate_limit_max_retries,
        )
    if name == "openai":
        return OpenAILLMProvider(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            base_url=settings.openai_base_url,
        )
    if name == "mock":
        return MockLLMProvider()
    raise ValueError(f"Unsupported LLM provider name: '{name}'")


def _has_credentials(name: str, settings: Settings) -> bool:
    if name == "mock":
        return True
    if name == "gemini":
        return bool(settings.gemini_api_key.strip())
    if name == "openai":
        return bool(settings.openai_api_key.strip())
    return False


def _resolve_chain_order(settings: Settings) -> list[str]:
    if settings.llm_fallback_chain.strip():
        raw_names = [p.strip().lower() for p in settings.llm_fallback_chain.split(",") if p.strip()]
        seen: list[str] = []
        for idx, name in enumerate(raw_names):
            if name in seen:
                continue
            # Keep primary (index 0) strict if explicitly chosen; skip unconfigured optional backups
            if idx > 0 and not _has_credentials(name, settings):
                logger.info("Skipping unconfigured optional LLM fallback '%s'", name)
                continue
            seen.append(name)
        return seen or [settings.llm_mode]

    # Auto chain: primary -> any other configured live provider -> deterministic mock
    order: list[str] = [settings.llm_mode]
    for candidate in ("gemini", "openai", "mock"):
        if candidate not in order and _has_credentials(candidate, settings):
            order.append(candidate)
    return order


def build_llm_provider(settings: Settings, *, allow_fallback: bool = True) -> LLMProvider:
    """Instantiate the configured LLM provider with optional circuit-breaker fallback chain."""
    if not allow_fallback or not settings.llm_fallback_enabled:
        return _build_single_provider(settings.llm_mode, settings)

    order = _resolve_chain_order(settings)
    if len(order) <= 1:
        return _build_single_provider(order[0], settings)

    chain = [(name, _build_single_provider(name, settings)) for name in order]
    return FallbackChainLLMProvider(
        chain,
        failure_threshold=settings.llm_circuit_failure_threshold,
        recovery_timeout_seconds=settings.llm_circuit_recovery_seconds,
    )
