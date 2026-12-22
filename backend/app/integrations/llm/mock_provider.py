import re
from datetime import date

from app.core.pii import redact_text
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.schemas import ExtractedTurn, LLMUsage, ReplyGenerationRequest

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_PINCODE_RE = re.compile(r"\b(\d{5,6})\b")
_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_ROMANIZED_TAMIL_REFUSAL_RE = re.compile(
    r"\b(?:vendam|venam|venndaam|order\s+pannala|"
    r"thiruppi\s+anup+unga|thiruppi\s+eduthukonga)\b",
    re.I,
)

_HINGLISH_MARKERS = (
    "haan",
    "nahi",
    "kal",
    "parso",
    "bhai",
    "bhaiya",
    "bhej",
    "karo",
    "karta",
    "karna",
    "hai",
    "sahi",
    "chahiye",
    "ghar",
    "theek",
    "dopahar",
    "subah",
    "shaam",
    "galat",
    "ke paas",
    "batao",
    "kaun",
    "wapas",
    "bhejo",
    "le jao",
    "maine",
    "kiya",
    "aaj",
)

_CONFIRM_PHRASES = (
    "yes, correct",
    "yes correct",
    "yes",
    "confirm",
    "haan sahi hai",
    "haan",
    "sahi hai",
    "theek hai",
    "हाँ, सही है",
    "हाँ सही है",
    "हाँ",
    "ஆம், சரி",
    "ஆம் சரி",
    "சரி",
)

_REJECT_PHRASES = (
    "no, change",
    "wrong",
    "not correct",
    "galat hai",
    "change",
    "nahi, badlo",
)


def _detect_language(msg: str, preferred_language: str | None) -> str:
    if _TAMIL_RE.search(msg):
        return "ta"
    if _DEVANAGARI_RE.search(msg):
        return "hi"
    lower = msg.lower()
    if any(re.search(rf"\b{re.escape(w)}\b", lower) for w in _HINGLISH_MARKERS):
        return "hinglish"
    if preferred_language in {"en", "hi", "hinglish", "ta"}:
        return preferred_language
    return "en"


def _extract_address_parts(msg: str) -> tuple[str | None, str | None, str | None]:
    pin_match = _PINCODE_RE.search(msg)
    pincode = pin_match.group(1) if pin_match else None

    # Strip common address prefixes across en / hinglish / hi / ta
    cleaned = re.sub(
        r"^(?:the\s+address\s+is\s+wrong\.?\s*(?:it\s+is)?|"
        r"house\s+no\.?\s+is\s+missing\.?\s*(?:full\s+address:)?|"
        r"address\s+galat\s+hai\.?|"
        r"ghar\s+ka\s+number\s+missing\s+tha\.?|"
        r"पता\s+गलत\s+है[।.]?|"
        r"मकान\s+नंबर\s+नहीं\s+था[।.]?|"
        r"முகவரி\s+தவறு\.?|"
        r"வீட்டு\s+எண்\s+இல்லை\.?)\s*",
        "",
        msg.strip(),
        flags=re.I,
    )

    # Remove trailing pincode phrase
    without_pin = re.sub(
        r",?\s*(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)?\s*\b\d{5,6}\b\s*(?:hai)?\s*$",
        "",
        cleaned,
        flags=re.I,
    ).strip(" ,.")

    landmark: str | None = None
    line1: str | None = None

    # Match "near X", "landmark X", "X ke paas", "X के पास", "X அருகில்"
    m_prefix = re.search(
        r"(?:^|,\s*|\s+)(?:near|landmark)\s+(.+)$",
        without_pin,
        flags=re.I,
    )
    m_hi_suffix = re.search(
        r"(?:^|,\s*|\s+)([^,]+?)\s+(?:ke\s+paas|के\s+पास|அருகில்)\s*$",
        without_pin,
        flags=re.I,
    )

    if m_hi_suffix:
        landmark = m_hi_suffix.group(1).strip(" ,.")
        line1 = without_pin[: m_hi_suffix.start()].strip(" ,.")
    elif m_prefix:
        landmark = m_prefix.group(1).strip(" ,.")
        line1 = without_pin[: m_prefix.start()].strip(" ,.")
    elif (
        "," in without_pin
        and len(without_pin) >= 8
        and (
            pincode is not None
            or re.search(
                r"\b(?:flat|house|h\.?\s*no|plot|sector|block|road|street|lane|nagar|"
                r"colony|apt|apartment|floor|society|vihar|enclave|tower)\b",
                without_pin,
                re.I,
            )
        )
    ):
        line1 = without_pin

    if line1 and len(line1) < 3:
        line1 = None
    if landmark and len(landmark) < 2:
        landmark = None
    return line1, landmark, pincode


class MockLLMProvider(LLMProvider):
    """Deterministic offline LLM provider for multilingual parsing without a Gemini key."""

    provider_name = "mock"

    def extract_turn(
        self,
        sanitized_message: str,
        reason_code: str,
        current_state: str,
        preferred_language: str | None = None,
    ) -> ExtractedTurn:
        msg = redact_text(sanitized_message).strip()
        lower = msg.lower()
        lang = _detect_language(msg, preferred_language)
        usage = LLMUsage(input_tokens=max(20, len(msg) // 3), output_tokens=28)

        # Confirmation / rejection when awaiting confirmation
        if current_state == "AWAITING_CONFIRMATION":
            if any(p == lower.strip(" .!") or p in lower for p in _CONFIRM_PHRASES):
                return ExtractedTurn(language=lang, intent="confirm", usage=usage)
            if any(p in lower for p in _REJECT_PHRASES) or lower in {"no", "nahi", "नहीं", "இல்லை"}:
                return ExtractedTurn(language=lang, intent="reject", usage=usage)

        # Explicit pincode correction turn (e.g. "Sorry, 411021 hai" or "மன்னிக்கவும், 641012")
        pin_only = _PINCODE_RE.search(msg)
        if pin_only and current_state in {"COLLECTING_INFO", "VALIDATING"}:
            line1, landmark, pincode = _extract_address_parts(msg)
            return ExtractedTurn(
                language=lang,
                intent="address_update",
                line1=line1,
                landmark=landmark,
                pincode=pincode,
                usage=usage,
            )

        # Explicit ISO date
        iso_match = _ISO_DATE_RE.search(msg)
        requested_date = date.fromisoformat(iso_match.group(1)) if iso_match else None

        # Relative day offsets across en / hinglish / hi / ta
        # Check "day after tomorrow" / Tamil "நாளை மறுநாள்" BEFORE "tomorrow" / "நாளை"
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

        if day_offset is not None or requested_date is not None or slot is not None:
            return ExtractedTurn(
                language=lang,
                intent="reattempt",
                day_offset=day_offset,
                requested_date=requested_date,
                slot=slot,
                usage=usage,
            )

        line1, landmark, pincode = _extract_address_parts(msg)
        if (
            pincode
            or line1
            or landmark
            or any(k in lower for k in ("address", "house", "flat", "पता", "முகவரி"))
        ):
            return ExtractedTurn(
                language=lang,
                intent="address_update",
                line1=line1,
                landmark=landmark,
                pincode=pincode,
                usage=usage,
            )

        if any(
            k in lower
            for k in (
                "online",
                "upi",
                "prepaid",
                "payment link",
                "pay now",
                "ऑनलाइन",
                "ஆன்லைன",
            )
        ):
            return ExtractedTurn(language=lang, intent="prepaid", usage=usage)

        if any(
            k in lower
            for k in (
                "never ordered",
                "nahi kiya",
                "don't want",
                "nahi chahiye",
                "cancel",
                "return",
                "wapas",
                "वापस",
                "रद्द",
                "ऑर्डर नहीं किया",
                "ஆர்டர் செய்யவில்லை",
                "ரத்து",
                "வேண்டாம்",
                "திருப்பி அனுப்ப",
            )
        ) or _ROMANIZED_TAMIL_REFUSAL_RE.search(lower):
            return ExtractedTurn(
                language=lang,
                intent="rto",
                reason_summary="CUSTOMER_CANCEL_OR_NOT_ORDERED",
                usage=usage,
            )

        return ExtractedTurn(language=lang, intent="unclear", usage=usage)

    def generate_reply(self, request: ReplyGenerationRequest) -> tuple[str, int, int]:
        reply = f"[{request.brand}] {request.workflow_instruction}"
        return reply, 40, max(16, len(reply) // 4)
