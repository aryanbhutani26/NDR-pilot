import json
import random
import re
import time
from collections.abc import Callable
from typing import Any, Literal

from google import genai
from google.genai import types
from pydantic import BaseModel

from app.core.logging import get_logger
from app.core.pii import redact_text, sanitize_exception_message
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.schemas import ExtractedTurn, LLMUsage, ReplyGenerationRequest

logger = get_logger(__name__)

_RATE_LIMIT_MARKERS = ("429", "RESOURCE_EXHAUSTED", "RATE_LIMIT", "QUOTA")
_TRANSIENT_MARKERS = ("503", "502", "504", "500", "UNAVAILABLE")
_RETRY_DELAY_RE = re.compile(
    r"(?:retry(?:\s+in|\s+after|Delay[\"':\s]*))[:\s]*(\d+(?:\.\d+)?)\s*s",
    re.I,
)


def is_rate_limit_error(message: str) -> bool:
    upper = message.upper()
    return any(tok in upper for tok in _RATE_LIMIT_MARKERS)


def extract_retry_delay_seconds(message: str) -> float | None:
    match = _RETRY_DELAY_RE.search(message)
    if not match:
        return None
    try:
        return max(0.01, float(match.group(1)))
    except ValueError:
        return None


def _clean_opt_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped or stripped.lower() in {"null", "none", "n/a"}:
        return None
    return stripped


class _GeminiTurnSchema(BaseModel):
    """Gemini-compatible JSON schema (no default values, no nested usage)."""

    language: Literal["en", "hi", "hinglish", "ta"]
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
    ]
    day_offset: int | None
    requested_date: str | None
    slot: Literal["morning", "afternoon", "evening"] | None
    line1: str | None
    landmark: str | None
    pincode: str | None
    reason_summary: str | None


class GeminiLLMProvider(LLMProvider):
    """Gemini API provider with rate-limit reset wait, retries, PII scrubbing, and schemas."""

    provider_name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        sleep_fn: Callable[[float], None] = time.sleep,
        rate_limit_wait_seconds: float = 62.0,
        rate_limit_max_retries: int = 3,
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY must be set when LLM_MODE=gemini")
        self._api_key = api_key
        self._client = genai.Client(api_key=api_key)
        self._model = model
        self._max_retries = max_retries
        self._base_backoff = base_backoff_seconds
        self._sleep = sleep_fn
        self._rate_limit_wait_seconds = max(0.01, rate_limit_wait_seconds)
        self._rate_limit_max_retries = max(0, rate_limit_max_retries)
        self.rate_limit_waits = 0

    def _call_with_retry(self, call_fn: Callable[[], Any]) -> Any:
        transient_attempt = 0
        rate_limit_attempt = 0
        while True:
            try:
                return call_fn()
            except Exception as exc:
                safe_msg = sanitize_exception_message(exc, (self._api_key,))
                if is_rate_limit_error(safe_msg):
                    if rate_limit_attempt >= self._rate_limit_max_retries:
                        raise RuntimeError(safe_msg) from None
                    rate_limit_attempt += 1
                    self.rate_limit_waits += 1
                    parsed_wait = extract_retry_delay_seconds(safe_msg)
                    delay = (
                        min(parsed_wait, self._rate_limit_wait_seconds + 10.0)
                        if parsed_wait is not None
                        else self._rate_limit_wait_seconds
                    )
                    logger.warning(
                        "Gemini rate limit hit; waiting %.2fs for quota reset (attempt %d/%d)",
                        delay,
                        rate_limit_attempt,
                        self._rate_limit_max_retries,
                    )
                    self._sleep(delay)
                    continue

                is_transient = any(tok in safe_msg.upper() for tok in _TRANSIENT_MARKERS)
                if not is_transient or transient_attempt >= self._max_retries:
                    raise RuntimeError(safe_msg) from None
                delay = self._base_backoff * (2**transient_attempt) + random.uniform(0.05, 0.25)
                transient_attempt += 1
                self._sleep(delay)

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
            "Classify language as 'en', 'hi' (Devanagari script), 'hinglish' (Hindi in Latin "
            "script), or 'ta' (Tamil script or Romanized Tamil).\n"
            "Intent rules:\n"
            "- 'reattempt': asks to reschedule/deliver later (relative days: today/aaj=0, "
            "tomorrow/kal=1, day after tomorrow/parso=2; slots: morning/subah, "
            "afternoon/dopahar, evening/shaam).\n"
            "- 'address_update': shares or fixes address/flat/landmark/pincode.\n"
            "- 'prepaid': asks for online payment / UPI / payment link.\n"
            "- 'rto': refuses parcel, cancels order, says never ordered, or asks to send/take "
            "it back (e.g. don't want, cancel, wapas bhejo, வேண்டாம், திருப்பி அனுப்புங்கள்).\n"
            "- 'confirm': ONLY when current_state is AWAITING_CONFIRMATION and customer agrees "
            "(yes, correct, haan sahi hai, ஆம் சரி).\n"
            "- 'reject': ONLY when current_state is AWAITING_CONFIRMATION and customer asks to "
            "change/correct the proposed summary.\n"
            "- 'opt_out': asks to stop messages; 'abuse': hostile/profane; 'ask_discount': asks "
            "for discount/refund/free delivery; 'off_topic': unrelated; 'unclear': ambiguous.\n"
            f"NDR reason: {reason_code}\n"
            f"Current workflow state: {current_state}\n"
            f"Preferred language hint: {preferred_language or 'unknown'}\n"
            f"Customer message: {clean_msg}"
        )
        response = self._call_with_retry(
            lambda: self._client.models.generate_content(
                model=self._model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                    response_schema=_GeminiTurnSchema,
                ),
            )
        )
        if not getattr(response, "text", None):
            raise RuntimeError("Gemini returned empty extraction payload")
        raw_dict = json.loads(response.text)
        if not isinstance(raw_dict, dict):
            raise RuntimeError("Gemini returned non-object JSON payload")
        slot_raw = _clean_opt_str(raw_dict.get("slot"))
        parsed = ExtractedTurn.model_validate(
            {
                "language": raw_dict.get("language"),
                "intent": raw_dict.get("intent"),
                "day_offset": raw_dict.get("day_offset"),
                "requested_date": _clean_opt_str(raw_dict.get("requested_date")),
                "slot": slot_raw.lower() if slot_raw else None,
                "line1": _clean_opt_str(raw_dict.get("line1")),
                "landmark": _clean_opt_str(raw_dict.get("landmark")),
                "pincode": _clean_opt_str(raw_dict.get("pincode")),
                "reason_summary": raw_dict.get("reason_summary") or "",
            }
        )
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
        response = self._call_with_retry(
            lambda: self._client.models.generate_content(
                model=self._model,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.2),
            )
        )
        usage_meta = getattr(response, "usage_metadata", None)
        in_tok = getattr(usage_meta, "prompt_token_count", 0) or 0 if usage_meta else 0
        out_tok = getattr(usage_meta, "candidates_token_count", 0) or 0 if usage_meta else 0
        return (getattr(response, "text", None) or "").strip(), in_tok, out_tok
