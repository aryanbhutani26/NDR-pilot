import re

from app.core.pii import redact_text
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.schemas import ExtractedTurn, LLMUsage, ReplyGenerationRequest

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_PINCODE_RE = re.compile(r"\b(\d{5,6})\b")


class MockLLMProvider(LLMProvider):
    """Deterministic offline LLM provider for development and unit testing without an API key."""

    def extract_turn(
        self,
        sanitized_message: str,
        reason_code: str,
        current_state: str,
        preferred_language: str | None = None,
    ) -> ExtractedTurn:
        msg = redact_text(sanitized_message).strip()
        lower = msg.lower()

        if _TAMIL_RE.search(msg):
            lang = "ta"
        elif _DEVANAGARI_RE.search(msg):
            lang = "hi"
        elif any(
            w in lower for w in ("haan", "nahi", "kal", "parso", "bhai", "bhej", "karo", "hai")
        ):
            lang = "hinglish"
        else:
            valid_langs = {"en", "hi", "hinglish", "ta"}
            lang = preferred_language if preferred_language in valid_langs else "en"

        usage = LLMUsage(input_tokens=max(20, len(msg) // 3), output_tokens=24)

        if any(tok in lower for tok in ("yes, correct", "haan sahi hai", "हाँ, सही है", "ஆம், சரி")):
            return ExtractedTurn(language=lang, intent="confirm", usage=usage)

        pin_match = _PINCODE_RE.search(msg)
        pincode = pin_match.group(1) if pin_match else None

        day_offset = None
        if any(k in lower for k in ("day after tomorrow", "parso", "परसों", "நாளை மறுநாள்")):
            day_offset = 2
        elif any(k in lower for k in ("tomorrow", "kal", "कल", "நாளை")):
            day_offset = 1
        elif any(k in lower for k in ("today", "aaj", "आज", "இன்று")):
            day_offset = 0

        slot = None
        if any(k in lower for k in ("morning", "subah", "सुबह", "காலை")):
            slot = "morning"
        elif any(k in lower for k in ("afternoon", "dopahar", "दोपहर", "மதியம்")):
            slot = "afternoon"
        elif any(k in lower for k in ("evening", "shaam", "शाम", "மாலை")):
            slot = "evening"

        if day_offset is not None or slot is not None:
            return ExtractedTurn(
                language=lang,
                intent="reattempt",
                day_offset=day_offset,
                slot=slot,
                usage=usage,
            )

        if pincode or "address" in lower or "पता" in msg or "முகவரி" in msg:
            return ExtractedTurn(
                language=lang,
                intent="address_update",
                pincode=pincode,
                usage=usage,
            )

        if any(k in lower for k in ("online", "upi", "prepaid", "ऑनलाइन", "ஆன்லைன்")):
            return ExtractedTurn(language=lang, intent="prepaid", usage=usage)

        if any(k in lower for k in ("cancel", "never ordered", "return", "रद्द", "ரத்து")):
            return ExtractedTurn(language=lang, intent="rto", usage=usage)

        return ExtractedTurn(language=lang, intent="unclear", usage=usage)

    def generate_reply(self, request: ReplyGenerationRequest) -> tuple[str, int, int]:
        reply = f"[{request.brand}] {request.workflow_instruction}"
        return reply, 40, max(16, len(reply) // 4)
