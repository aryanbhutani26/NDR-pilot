from google import genai
from google.genai import types

from app.core.pii import redact_text, sanitize_exception_message
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.schemas import ExtractedTurn, LLMUsage, ReplyGenerationRequest


class GeminiLLMProvider(LLMProvider):
    """Gemini API provider with strict PII scrubbing and Pydantic-validated JSON output."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash") -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY must be set when LLM_MODE=gemini")
        self._api_key = api_key
        self._client = genai.Client(api_key=api_key)
        self._model = model

    def extract_turn(
        self,
        sanitized_message: str,
        reason_code: str,
        current_state: str,
        preferred_language: str | None = None,
    ) -> ExtractedTurn:
        clean_msg = redact_text(sanitized_message)
        prompt = (
            "You are a strict JSON parser for an Indian e-commerce NDR delivery chat.\n"
            "Do NOT invent details not stated by the customer.\n"
            "Classify language as 'en', 'hi' (Devanagari), 'hinglish', or 'ta' (Tamil).\n"
            "Relative days: today/aaj=0, tomorrow/kal=1, day after tomorrow/parso=2.\n"
            "Slots: morning/subah, afternoon/dopahar, evening/shaam.\n"
            "For address updates, split house/flat+street into line1, nearby place into landmark, "
            "and pin into pincode.\n"
            f"NDR reason: {reason_code}\n"
            f"Current workflow state: {current_state}\n"
            f"Preferred language hint: {preferred_language or 'unknown'}\n"
            f"Customer message: {clean_msg}"
        )
        try:
            response = self._client.models.generate_content(
                model=self._model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=ExtractedTurn,
                ),
            )
        except Exception as exc:
            raise RuntimeError(sanitize_exception_message(exc, (self._api_key,))) from None
        parsed = ExtractedTurn.model_validate_json(response.text)
        usage_meta = getattr(response, "usage_metadata", None)
        if usage_meta is not None:
            parsed.usage = LLMUsage(
                input_tokens=getattr(usage_meta, "prompt_token_count", 0) or 0,
                output_tokens=getattr(usage_meta, "candidates_token_count", 0) or 0,
            )
        return parsed

    def generate_reply(self, request: ReplyGenerationRequest) -> tuple[str, int, int]:
        prompt = (
            "Write a short, polite, customer-facing delivery chat message.\n"
            "Rules: Never offer discounts, refunds, or free delivery. "
            "Never ask for or repeat phone numbers.\n"
            f"Language: {request.language}\n"
            f"Brand: {request.brand} (tone: {request.brand_tone})\n"
            f"NDR reason: {request.reason_code}\n"
            f"COD amount: INR {request.cod_amount}\n"
            f"Instruction: {redact_text(request.workflow_instruction)}\n"
        )
        try:
            response = self._client.models.generate_content(
                model=self._model,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.2),
            )
        except Exception as exc:
            raise RuntimeError(sanitize_exception_message(exc, (self._api_key,))) from None
        usage_meta = getattr(response, "usage_metadata", None)
        in_tok = getattr(usage_meta, "prompt_token_count", 0) or 0 if usage_meta else 0
        out_tok = getattr(usage_meta, "candidates_token_count", 0) or 0 if usage_meta else 0
        return (response.text or "").strip(), in_tok, out_tok
