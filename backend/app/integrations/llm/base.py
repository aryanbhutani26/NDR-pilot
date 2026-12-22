from abc import ABC, abstractmethod

from app.integrations.llm.schemas import ExtractedTurn, ReplyGenerationRequest


class LLMProvider(ABC):
    """Provider abstraction so Gemini, OpenAI, fallback chains, and mock LLMs are swappable."""

    provider_name: str = "llm"

    @property
    def active_provider_name(self) -> str:
        """Return the concrete provider identifier responsible for the last operation."""
        return self.provider_name

    @abstractmethod
    def extract_turn(
        self,
        sanitized_message: str,
        reason_code: str,
        current_state: str,
        preferred_language: str | None = None,
    ) -> ExtractedTurn:
        """Extract structured intent and entities from a PII-scrubbed message."""

    @abstractmethod
    def generate_reply(self, request: ReplyGenerationRequest) -> tuple[str, int, int]:
        """Generate a multilingual customer reply. Returns (text, input_tokens, output_tokens)."""
