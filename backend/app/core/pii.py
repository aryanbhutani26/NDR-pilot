import hashlib
import re
from typing import Any

# Indian 10-digit mobile numbers (optional +91 / 0 prefix) and generic long digit strings
_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?[6-9]\d{9}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+[a-z0-9\-._~+/]+=*|aiza[0-9a-z\-_]{20,})")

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
    "tms_api_key",
    "api_key",
    "gemini_api_key",
    "authorization",
    "token",
    "secret",
    "prompt",
    "raw_message",
    "customer_message",
}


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


def redact_text(text: str, extra_literals: tuple[str, ...] = ()) -> str:
    """Scrub phones, emails, API tokens, and explicit PII literals from free text."""
    if not text:
        return text
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", text)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _BEARER_RE.sub("[REDACTED_TOKEN]", cleaned)
    for literal in extra_literals:
        if literal and len(literal.strip()) >= 3:
            cleaned = re.sub(re.escape(literal.strip()), "[REDACTED_PII]", cleaned, flags=re.I)
    return cleaned


def sanitize_dict(data: Any) -> Any:
    """Recursively redact sensitive keys and PII values before logging or reporting."""
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for k, v in data.items():
            key_lower = str(k).lower()
            if key_lower in SENSITIVE_KEYS:
                if "phone" in key_lower and isinstance(v, str):
                    sanitized[k] = mask_phone(v)
                elif "name" in key_lower and isinstance(v, str):
                    sanitized[k] = mask_name(v)
                else:
                    sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = sanitize_dict(v)
        return sanitized
    if isinstance(data, list):
        return [sanitize_dict(item) for item in data]
    if isinstance(data, str):
        return redact_text(data)
    return data
