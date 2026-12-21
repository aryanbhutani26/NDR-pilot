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


@dataclass(frozen=True)
class SafetyCheckResult:
    trigger: str | None  # "opt_out" | "abuse" | "no_promise" | "off_topic" | None
    matched_rule: str | None = None


def detect_pre_llm_safety(message: str) -> SafetyCheckResult:
    """Run deterministic safety checks BEFORE calling any LLM."""
    text = (message or "").strip()
    if not text:
        return SafetyCheckResult(trigger=None)

    if _STOP_EXACT_RE.match(text) or _STOP_PHRASE_RE.search(text):
        return SafetyCheckResult(trigger="opt_out", matched_rule="STOP_OPT_OUT")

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

    - Always strips phone numbers, emails, bearer/API tokens, and stored customer name/phone.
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
    return redact_text(message, extra_literals=tuple(literals))


def sanitize_outbound_reply(reply: str, fallback: str) -> str:
    """Ensure no outbound message leaks PII or makes prohibited financial promises."""
    cleaned = redact_text(reply).strip()
    if not cleaned or _FORBIDDEN_PROMISE_OUT_RE.search(cleaned):
        return fallback
    return cleaned
