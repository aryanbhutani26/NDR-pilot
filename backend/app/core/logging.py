import logging
import sys

from app.core.config import get_settings
from app.core.pii import redact_for_logs


def _runtime_secret_literals() -> tuple[str, ...]:
    try:
        settings = get_settings()
    except Exception:
        return ()
    candidates = (
        settings.tms_api_key,
        settings.gemini_api_key,
        settings.ops_api_token,
        settings.ops_auth_secret,
    )
    return tuple(s for s in candidates if s and len(s.strip()) >= 6)


class PIIRedactingFilter(logging.Filter):
    """Ensure accidental PII, payment links, DSNs, and secrets are redacted from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        secrets = _runtime_secret_literals()
        if isinstance(record.msg, str):
            record.msg = redact_for_logs(record.msg, runtime_secrets=secrets)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_for_logs(a, runtime_secrets=secrets) if isinstance(a, str) else a
                    for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_for_logs(v, runtime_secrets=secrets) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


class RedactingFormatter(logging.Formatter):
    """Formatter that also scrubs formatted exception tracebacks and messages."""

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return redact_for_logs(formatted, runtime_secrets=_runtime_secret_literals())


def configure_logging(level: str = "INFO") -> None:
    """Configure application logging with PII and secret redaction enabled."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    formatter = RedactingFormatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(formatter)
        handler.addFilter(PIIRedactingFilter())
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.setFormatter(formatter)
            if not any(isinstance(f, PIIRedactingFilter) for f in handler.filters):
                handler.addFilter(PIIRedactingFilter())


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
