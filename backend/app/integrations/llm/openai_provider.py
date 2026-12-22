"""OpenAI Chat Completions LLM provider with retries, strict JSON schema, and PII scrubbing."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.core.pii import redact_text, sanitize_exception_message
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.schemas import ExtractedTurn, LLMUsage, ReplyGenerationRequest

_OPENAI_TURN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "language",
        "intent",
        "day_offset",
        "requested_date",
        "slot",
        "line1",
        "landmark",
        "pincode",
        "reason_summary",
    ],
    "properties": {
        "language": {"type": "string", "enum": ["en", "hi", "hinglish", "ta"]},
        "intent": {
            "type": "string",
            "enum": [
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
            ],
        },
        "day_offset": {"type": ["integer", "null"]},
        "requested_date": {"type": ["string", "null"]},
        "slot": {
            "type": ["string", "null"],
            "enum": ["morning", "afternoon", "evening", None],
        },
        "line1": {"type": ["string", "null"]},
        "landmark": {"type": ["string", "null"]},
        "pincode": {"type": ["string", "null"]},
        "reason_summary": {"type": ["string", "null"]},
    },
}


def _clean_opt_str(value: Any) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    if not stripped or stripped.lower() in {"null", "none", "n/a"}:
        return None
    return stripped


class OpenAILLMProvider(LLMProvider):
    """OpenAI provider via httpx with strict schema parsing, retries, and secret scrubbing."""

    provider_name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ValueError("OPENAI_API_KEY must be set when OpenAI provider is enabled")
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._base_backoff = base_backoff_seconds
        self._client = client
        self._sleep = sleep_fn

    def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        for attempt in range(self._max_retries + 1):
            owns_client = self._client is None
            http_client = self._client or httpx.Client(timeout=self._timeout)
            try:
                resp = http_client.post(url, json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                safe_msg = sanitize_exception_message(exc, (self._api_key,))
                if attempt >= self._max_retries:
                    raise RuntimeError(f"OpenAI transport error: {safe_msg}") from None
                delay = self._base_backoff * (2**attempt) + random.uniform(0.05, 0.25)
                self._sleep(delay)
                continue
            finally:
                if owns_client:
                    http_client.close()

            if resp.status_code in {429, 500, 502, 503, 504}:
                if attempt >= self._max_retries:
                    raise RuntimeError(f"OpenAI HTTP {resp.status_code} after retries")
                raw_ra = resp.headers.get("Retry-After")
                try:
                    delay = max(0.1, float(raw_ra)) if raw_ra else (
                        self._base_backoff * (2**attempt) + random.uniform(0.05, 0.25)
                    )
                except ValueError:
                    delay = self._base_backoff * (2**attempt)
                self._sleep(delay)
                continue

            if resp.status_code >= 400:
                safe_err = sanitize_exception_message(
                    RuntimeError(f"OpenAI HTTP {resp.status_code}: {resp.text[:300]}"),
                    (self._api_key,),
                )
                raise RuntimeError(safe_err)

            return resp.json()
        raise AssertionError("Unreachable")

    def extract_turn(
        self,
        sanitized_message: str,
        reason_code: str,
        current_state: str,
        preferred_language: str | None = None,
    ) -> ExtractedTurn:
        clean_msg = redact_text(sanitized_message)
        system_prompt = (
            "You are a strict JSON parser for an Indian e-commerce NDR delivery chat.\n"
            "Do NOT invent details not stated by the customer.\n"
            "Classify language as 'en', 'hi' (Devanagari script), 'hinglish' (Hindi in Latin "
            "script), or 'ta' (Tamil script or Romanized Tamil).\n"
            "Intent rules:\n"
            "- 'reattempt': asks to reschedule/deliver later (today/aaj=0, tomorrow/kal=1, "
            "day after tomorrow/parso=2; slots: morning/subah, afternoon/dopahar, evening/shaam).\n"
            "- 'address_update': shares or fixes address/flat/landmark/pincode.\n"
            "- 'prepaid': asks for online payment / UPI / payment link.\n"
            "- 'rto': refuses parcel, cancels order, says never ordered, or asks to send/take "
            "it back (don't want, cancel, wapas bhejo, வேண்டாம், திருப்பி அனுப்புங்கள்).\n"
            "- 'confirm': ONLY when current_state is AWAITING_CONFIRMATION and customer agrees.\n"
            "- 'reject': ONLY when current_state is AWAITING_CONFIRMATION and asks to change.\n"
            "- 'opt_out': asks to stop messages; 'abuse': hostile; 'ask_discount': asks for "
            "discount/refund/free delivery; 'off_topic': unrelated; 'unclear': ambiguous."
        )
        user_prompt = (
            f"NDR reason: {reason_code}\n"
            f"Current workflow state: {current_state}\n"
            f"Preferred language hint: {preferred_language or 'unknown'}\n"
            f"Customer message: {clean_msg}"
        )
        data = self._post_chat(
            {
                "model": self._model,
                "temperature": 0.0,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "extracted_turn",
                        "strict": True,
                        "schema": _OPENAI_TURN_JSON_SCHEMA,
                    },
                },
            }
        )
        choices = data.get("choices") or []
        content = (choices[0].get("message") or {}).get("content", "") if choices else ""
        if not content:
            raise RuntimeError("OpenAI returned empty extraction payload")
        raw_dict = json.loads(content)
        if not isinstance(raw_dict, dict):
            raise RuntimeError("OpenAI returned non-object JSON payload")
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
        usage = data.get("usage") or {}
        parsed.usage = LLMUsage(
            input_tokens=int(usage.get("prompt_tokens", 0) or 0),
            output_tokens=int(usage.get("completion_tokens", 0) or 0),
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
        data = self._post_chat(
            {
                "model": self._model,
                "temperature": 0.2,
                "messages": [{"role": "user", "content": prompt}],
            }
        )
        choices = data.get("choices") or []
        text = str((choices[0].get("message") or {}).get("content", "") if choices else "").strip()
        usage = data.get("usage") or {}
        return (
            text,
            int(usage.get("prompt_tokens", 0) or 0),
            int(usage.get("completion_tokens", 0) or 0),
        )
