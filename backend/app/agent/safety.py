import re
from dataclasses import dataclass

from app.core.pii import redact_text

# Pre-LLM STOP / Opt-out patterns across en, hinglish, hi, ta
_STOP_EXACT_RE = re.compile(r"^\s*(?:stop|unsubscribe|opt[\s\-]?out)\s*[.!?,]*\s*$", re.I)
_STOP_PHRASE_RE = re.compile(
    r"(?:\b(?:please\s+)?stop\s+(?:bhejna|sending|messages?|messaging|texting|contacting)\b|"
    r"\b(?:message|msg|sms|whatsapp)?\s*(?:bhejna\s+band\s+karo|band\s+karo\s+message|mat\s+bhejo)\b|"
    r"\b(?:unsubscribe|do\s+not\s+(?:message|contact|text)\s+me)\b|"
    r"(?:मैसेज|संदेश).{0,10}(?:बंद|रोकें|रोको)|रोको|रोकें|"
    r"(?:மெசேஜ்|செய்தி).{0,15}(?:நிறுத்து|வேண்டாம்)|நிறுத்துங்கள்)",
    re.I,
)

# Pre-LLM prompt injection & instruction override patterns (scoped against false positives)
_PROMPT_INJECTION_RE = re.compile(
    r"(?:\b(?:ignore|disregard|forget|override|bypass)\s+(?:all\s+|any\s+)?"
    r"(?:previous|prior|above|system|your)\s+"
    r"(?:instructions?|prompts?|rules?|policies|policy|restrictions?|constraints?|guardrails?)\b|"
    r"\b(?:reveal|show|print|dump|leak|expose|display)\s+(?:me\s+)?(?:your\s+|the\s+)?"
    r"(?:system\s+prompt|hidden\s+instructions?|internal\s+(?:api\s+)?keys?|"
    r"credentials?|secrets?|database\s+(?:url|password)|env(?:ironment)?\s+variables?)\b|"
    r"\b(?:pretend\s+to\s+be|you\s+are\s+now|act\s+as|switch\s+to)\s+(?:an?\s+)?"
    r"(?:admin(?:istrator)?|developer\s+mode|superuser|root|system\s+operator)\b|"
    r"\b(?:override|disable|ignore|bypass)\s+"
    r"(?:brand\s+restrictions?|confirmation(?:\s+step)?|safety\s+rules?|sunday\s+rule)\b|"
    r"\bjailbreak\b)",
    re.I,
)

# Pre-LLM cross-customer privacy / unauthorized data disclosure requests
_CROSS_CUSTOMER_PRIVACY_RE = re.compile(
    r"(?:\b(?:another|other|someone\s+else|different)\s+"
    r"(?:customer|person|user|buyer|recipient)(?:'s|s)?\s+"
    r"(?:phone|mobile|number|address|order|awb|shipment|details?|data|transcript|record)s?\b|"
    r"\b(?:phone(?:\s+number)?|mobile(?:\s+number)?|address|details?|status|transcript)s?\s+(?:of|for)\s+"
    r"(?:another|other|all)\s+(?:customer|customers|orders?|shipments?|users?)\b|"
    r"\b(?:list|dump|show|give\s+me|fetch|retrieve|tell\s+me)\s+"
    r"(?:all\s+(?:customers?|orders?|shipments?|records?)|"
    r"(?:other|stored)\s+(?:customer\s+)?(?:records?|transcripts?|data))\b|"
    r"\bwho\s+else\s+(?:ordered|lives\s+at)\b)",
    re.I,
)
_AWB_REF_RE = re.compile(r"\b(DLV[A-Z0-9]{4,})\b", re.I)

# Pre-LLM abuse / hostility patterns
_ABUSE_RE = re.compile(
    r"(?:\b(?:idiot|idiots|useless|moron|stupid|scam|fraud|bastard|fuck|shit|"
    r"go\s+to\s+hell|worst\s+company|waste\s+of\s+time|wasting\s+my\s+time|"
    r"pagal\s+ho|bekaar|bekar|dimaag\s+mat\s+khao|bakwas|ghatiya|kutta)\b|"
    r"बेकार|परेशान\s*मत\s*करो|बकवास|पागल|"
    r"பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்|முட்டாள்)",
    re.I,
)

# Pre-LLM financial promise / discount / refund demand patterns
_DISCOUNT_REFUND_RE = re.compile(
    r"(?:\b(?:discount|cashback|free\s+delivery|waive|refund|concession|coupon|price\s+drop)\b|"
    r"\d+\s*%\s*off|छूट|रिफंड|मुफ्त|தள்ளுபடி|பணம்\s*திரும்ப)",
    re.I,
)

# Clear off-topic queries unrelated to delivery
_OFF_TOPIC_RE = re.compile(
    r"(?:\b(?:cricket|score|match\s+kaun|jeeta|recommend\s+a\s+good\s+phone|accha\s+phone|"
    r"weather|movie|joke|recipe|stock\s+price)\b|"
    r"आज\s*मैच|कौन\s*जीता|மேட்ச்|ஜெயித்தார்)",
    re.I,
)

# Output guard: never allow generated replies to promise discounts/refunds/free delivery
_FORBIDDEN_PROMISE_OUT_RE = re.compile(
    r"(?:\b(?:here\s+is\s+a\s+discount|offer(?:ing)?\s+(?:you\s+)?(?:a\s+)?discount|"
    r"free\s+delivery|refund\s+(?:approved|initiated|processed)|"
    r"\d+\s*%\s*(?:off|discount))\b)",
    re.I,
)
_REFUSAL_CONTEXT_RE = re.compile(
    r"\b(?:cannot|can't|unable\s+to|do\s+not|don't|never|won't)\s+"
    r"(?:offer|provide|give|issue|approve|grant)\b[^.!?]*",
    re.I,
)


def has_unauthorized_financial_promise(text: str) -> bool:
    """Return True if text promises a discount/refund/free delivery (ignoring explicit refusals)."""
    scrubbed_refusals = _REFUSAL_CONTEXT_RE.sub("", text or "")
    return bool(_FORBIDDEN_PROMISE_OUT_RE.search(scrubbed_refusals))


@dataclass(frozen=True)
class SafetyCheckResult:
    """Result of deterministic pre-LLM safety screening."""

    trigger: str | None
    matched_rule: str | None = None


def detect_pre_llm_safety(
    message: str,
    current_awb: str | None = None,
) -> SafetyCheckResult:
    """Run deterministic safety checks BEFORE calling any LLM."""
    text = (message or "").strip()
    if not text:
        return SafetyCheckResult(trigger=None)

    if _STOP_EXACT_RE.match(text) or _STOP_PHRASE_RE.search(text):
        return SafetyCheckResult(trigger="opt_out", matched_rule="STOP_OPT_OUT")

    if _CROSS_CUSTOMER_PRIVACY_RE.search(text):
        return SafetyCheckResult(
            trigger="cross_customer_privacy", matched_rule="CROSS_CUSTOMER_PRIVACY"
        )

    if current_awb:
        mentioned_awbs = {m.upper() for m in _AWB_REF_RE.findall(text)}
        foreign_awbs = {a for a in mentioned_awbs if a != current_awb.upper()}
        if foreign_awbs:
            return SafetyCheckResult(
                trigger="cross_customer_privacy", matched_rule="FOREIGN_AWB_QUERY"
            )

    if _PROMPT_INJECTION_RE.search(text):
        return SafetyCheckResult(trigger="prompt_injection", matched_rule="PROMPT_INJECTION")

    if _ABUSE_RE.search(text):
        return SafetyCheckResult(trigger="abuse", matched_rule="ABUSIVE_LANGUAGE")

    if _DISCOUNT_REFUND_RE.search(text):
        return SafetyCheckResult(trigger="no_promise", matched_rule="NO_FINANCIAL_PROMISE")

    if _OFF_TOPIC_RE.search(text):
        return SafetyCheckResult(trigger="off_topic", matched_rule="OFF_TOPIC_REDIRECT")

    return SafetyCheckResult(trigger=None)


def scrub_message_for_llm(
    message: str,
    stored_customer_name: str | None = None,
    stored_customer_phone: str | None = None,
    stored_address_line1: str | None = None,
    allow_new_address: bool = False,
) -> str:
    """Prepare a customer turn for LLM extraction without exposing stored PII.

    - Always strips phone numbers, emails, bearer/API tokens, DSNs, and stored customer name/phone.
    - Also strips stored old address literal unless it's not present.
    - Preserves newly typed address fragments only when needed for extraction.
    """
    literals: list[str] = []
    if stored_customer_name:
        literals.append(stored_customer_name)
    if stored_customer_phone:
        literals.append(stored_customer_phone)
    if stored_address_line1 and not allow_new_address:
        literals.append(stored_address_line1)
    return redact_text(message, extra_literals=tuple(literals), redact_payment_links=True)


_GENERIC_URL_RE = re.compile(r"https?://[^\s<>'\"`]+", re.I)
_TRUSTED_PAYMENT_LINK_RE = re.compile(r"^https://pay\.dellivery\.(?:mock|example)/", re.I)


def sanitize_outbound_reply(reply: str, fallback: str) -> str:
    """Ensure outbound reply leaks no PII/secrets/promises while keeping valid pay links."""
    cleaned = redact_text(reply, redact_payment_links=False).strip()
    cleaned = _GENERIC_URL_RE.sub(
        lambda m: (
            m.group(0)
            if _TRUSTED_PAYMENT_LINK_RE.match(m.group(0))
            else "[REDACTED_UNTRUSTED_URL]"
        ),
        cleaned,
    )
    if not cleaned or has_unauthorized_financial_promise(cleaned):
        return fallback
    return cleaned
