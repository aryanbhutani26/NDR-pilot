from abc import ABC, abstractmethod

from app.integrations.llm.schemas import ExtractedTurn, ReplyGenerationRequest


class LLMProvider(ABC):
    """Provider abstraction so Gemini and offline mock LLMs are cleanly swappable."""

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
