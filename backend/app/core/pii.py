import hashlib
import re
from typing import Any

# Indian 10-digit mobile numbers (optional +91 / 0 prefix)
_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?[6-9]\d{9}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BEARER_RE = re.compile(
    r"(?i)\b(bearer\s+[a-z0-9\-._~+/]+=*|aiza[0-9a-z\-_]{20,}|sk-[a-z0-9\-_]{16,})"
)
_PAYMENT_URL_RE = re.compile(r"https?://[^\s\"'<>]*pay[^\s\"'<>]*", re.I)
_DSN_RE = re.compile(r"(?i)\b(?:postgres(?:ql)?(?:\+\w+)?|redis|rediss|mysql|mongodb)://[^\s\"'<>]+")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|api_key|tms_api_key|key|secret|auth|password|sig)=)[^&\s\"'<>]+"
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)((?:authorization|x-api-key|x-auth-token|cookie|set-cookie)\s*[:=]\s*)[^\r\n,;]+"
)
_KV_SECRET_RE = re.compile(
    r"(?i)(\b(?:password|passwd|secret|api_key|tms_api_key|gemini_api_key|"
    r"openai_api_key|ops_api_token|ops_reviewer_token)\s*[:=]\s*)[^\s,;\"']+"
)

SENSITIVE_KEYS = {
    "phone",
    "customer_phone",
    "mobile",
    "name",
    "customer_name",
    "address",
    "address_line1",
    "line1",
    "landmark",
    "street",
    "tms_api_key",
    "api_key",
    "gemini_api_key",
    "openai_api_key",
    "ops_api_token",
    "ops_reviewer_token",
    "ops_auth_secret",
    "authorization",
    "x-api-key",
    "cookie",
    "set-cookie",
    "token",
    "secret",
    "password",
    "database_url",
    "test_database_url",
    "redis_url",
    "dsn",
    "payment_link",
    "payment_link_url",
    "prompt",
    "raw_message",
    "customer_message",
}

_SENSITIVE_KEY_SUBSTRINGS = (
    "phone",
    "mobile",
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "authorization",
    "payment_link",
    "cookie",
)


def mask_phone(phone: str | None) -> str:
    """Return masked phone showing only the last 4 digits."""
    if not phone:
        return "****"
    digits = re.sub(r"\D", "", phone)
    if len(digits) <= 4:
        return "****"
    return f"{'*' * (len(digits) - 4)}{digits[-4:]}"


def mask_name(name: str | None) -> str:
    """Mask customer name for operational displays/logs."""
    if not name:
        return "***"
    parts = name.strip().split()
    return " ".join(f"{p[0]}***" if len(p) > 1 else "*" for p in parts)


def hash_secret(value: str) -> str:
    """One-way SHA-256 fingerprint for API keys; never persist plaintext keys."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def redact_text(
    text: str,
    extra_literals: tuple[str, ...] = (),
    redact_payment_links: bool = False,
) -> str:
    """Scrub phones, emails, API tokens, DSNs, secrets, and optional payment links."""
    if not text:
        return text
    cleaned = _DSN_RE.sub("[REDACTED_DSN]", text)
    cleaned = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _BEARER_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    if redact_payment_links:
        cleaned = _PAYMENT_URL_RE.sub("[REDACTED_PAYMENT_LINK]", cleaned)
    for literal in extra_literals:
        if literal and len(literal.strip()) >= 3:
            cleaned = re.sub(re.escape(literal.strip()), "[REDACTED_PII]", cleaned, flags=re.I)
    return cleaned


def redact_for_logs(text: str, runtime_secrets: tuple[str, ...] = ()) -> str:
    """Strict redaction for logs, exception strings, and evaluation reports."""
    return redact_text(text, extra_literals=runtime_secrets, redact_payment_links=True)


def sanitize_exception_message(exc: BaseException, runtime_secrets: tuple[str, ...] = ()) -> str:
    """Return a safe exception summary suitable for logs, DB error fields, and API errors."""
    parts: list[str] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    for _ in range(5):
        if cur is None or id(cur) in seen:
            break
        seen.add(id(cur))
        parts.append(
            redact_for_logs(f"{type(cur).__name__}: {cur}", runtime_secrets=runtime_secrets)
        )
        cur = cur.__cause__ or cur.__context__
    return " <- ".join(parts)[:500]


def _is_sensitive_key(key_lower: str) -> bool:
    if key_lower in SENSITIVE_KEYS:
        return True
    if key_lower in {
        "address_city",
        "address_pincode",
        "pincode",
        "city",
        "address_update",
        "address_issue",
        "invalid_address_without_validation",
    }:
        return False
    if "address" in key_lower or "street" in key_lower:
        return True
    return any(sub in key_lower for sub in _SENSITIVE_KEY_SUBSTRINGS)


def sanitize_dict(data: Any, redact_awb: bool = False) -> Any:
    """Recursively redact sensitive keys and PII values before logging or reporting."""
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for k, v in data.items():
            key_lower = str(k).lower()
            if redact_awb and key_lower == "awb":
                sanitized[k] = "[REDACTED_AWB]"
            elif _is_sensitive_key(key_lower):
                if "phone" in key_lower and isinstance(v, str):
                    sanitized[k] = mask_phone(v)
                elif "name" in key_lower and isinstance(v, str):
                    sanitized[k] = mask_name(v)
                else:
                    sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = sanitize_dict(v, redact_awb=redact_awb)
        return sanitized
    if isinstance(data, list):
        return [sanitize_dict(item, redact_awb=redact_awb) for item in data]
    if isinstance(data, str):
        return redact_for_logs(data)
    return data
