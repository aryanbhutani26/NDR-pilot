from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class MessagingError(RuntimeError):
    """Base exception for outbound messaging / WhatsApp provider errors."""


class MessagingTransientError(MessagingError):
    """Retryable upstream timeout, 429 rate-limit, or 5xx error prior to acceptance."""

    def __init__(self, message: str, *, status_code: int = 503, retry_after: float = 1.0) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class MessagingPermanentError(MessagingError):
    """Non-retryable rejection (e.g. invalid recipient number or policy block)."""

    def __init__(self, message: str, *, error_code: str = "PERMANENT_FAILURE") -> None:
        super().__init__(message)
        self.error_code = error_code


class MessagingAmbiguousError(MessagingError):
    """Timeout or dropped HTTP response after send dispatch; requires lookup before retry."""


class WhatsAppSendRequest(BaseModel):
    awb: str = Field(min_length=1)
    recipient_phone: str = Field(min_length=1, repr=False)
    recipient_phone_hash: str = Field(min_length=1)
    message_text: str = Field(min_length=1, repr=False)
    language: str = Field(min_length=1)
    client_correlation_id: str = Field(min_length=1)


class WhatsAppSendResult(BaseModel):
    provider_name: str
    accepted: bool
    delivered: bool
    provider_message_id: str | None = None
    delivery_status: Literal["DB_ONLY", "ACCEPTED", "DELIVERED"]
    accepted_at: datetime | None = None
    delivered_at: datetime | None = None


class WhatsAppReceiptDTO(BaseModel):
    provider_message_id: str
    client_correlation_id: str | None = None
    delivery_status: Literal["ACCEPTED", "DELIVERED", "FAILED"]
    error_code: str | None = None
    updated_at: datetime


class WhatsAppProvider(ABC):
    """Abstract outbound messaging provider separating DB persistence from BSP delivery."""

    provider_name: str = "unknown"
    supports_client_idempotency: bool = False
    supports_delivery_receipts: bool = False

    @abstractmethod
    def send_message(self, request: WhatsAppSendRequest) -> WhatsAppSendResult:
        """Attempt outbound delivery and report acceptance/delivery honestly."""

    @abstractmethod
    def lookup_message_status(
        self,
        *,
        provider_message_id: str | None = None,
        client_correlation_id: str | None = None,
    ) -> WhatsAppReceiptDTO | None:
        """Query provider status for ambiguous send reconciliation or receipt polling."""
