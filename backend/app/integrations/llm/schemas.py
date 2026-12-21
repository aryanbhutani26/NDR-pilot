from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class LLMUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class ExtractedTurn(BaseModel):
    """Structured interpretation returned by the LLM layer (validated via Pydantic)."""

    language: Literal["en", "hi", "hinglish", "ta"] = "en"
    intent: Literal[
        "reattempt",
        "address_update",
        "prepaid",
        "rto",
        "confirm",
        "reject",
        "opt_out",
        "abuse",
        "off_topic",
        "ask_discount",
        "unclear",
    ] = "unclear"
    day_offset: int | None = None
    requested_date: date | None = None
    slot: Literal["morning", "afternoon", "evening"] | None = None
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    reason_summary: str = ""
    usage: LLMUsage = Field(default_factory=LLMUsage)


class ReplyGenerationRequest(BaseModel):
    """Minimal, PII-scrubbed context sent to the LLM for reply generation."""

    language: Literal["en", "hi", "hinglish", "ta"]
    brand: str
    brand_tone: str = "empathetic_concise"
    reason_code: str
    cod_amount: int
    workflow_instruction: str
    city: str | None = None
    collected_summary: dict[str, str] = Field(default_factory=dict)
