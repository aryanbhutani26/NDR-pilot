from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field

from app.core.clock import Clock, SystemClock
from app.integrations.messaging.base import (
    MessagingAmbiguousError,
    MessagingPermanentError,
    MessagingTransientError,
    WhatsAppProvider,
    WhatsAppReceiptDTO,
    WhatsAppSendRequest,
    WhatsAppSendResult,
)


class DatabaseOnlyWhatsAppProvider(WhatsAppProvider):
    """Default local/offline adapter when no external WhatsApp BSP API is configured.

    Explicitly reports `accepted=False`, `delivered=False`, `delivery_status='DB_ONLY'`
    so persisted database messages are never misrepresented as WhatsApp deliveries.
    """

    provider_name = "db_only"
    supports_client_idempotency = True
    supports_delivery_receipts = False

    def send_message(self, request: WhatsAppSendRequest) -> WhatsAppSendResult:
        return WhatsAppSendResult(
            provider_name=self.provider_name,
            accepted=False,
            delivered=False,
            provider_message_id=None,
            delivery_status="DB_ONLY",
        )

    def lookup_message_status(
        self,
        *,
        provider_message_id: str | None = None,
        client_correlation_id: str | None = None,
    ) -> WhatsAppReceiptDTO | None:
        return None


@dataclass
class MockMessagingFaultConfig:
    transient_failures_before_success: int = 0
    transient_failure_awbs: set[str] | None = None
    permanent_failure_awbs: set[str] = field(default_factory=set)
    timeout_after_accept_awbs: set[str] = field(default_factory=set)
    auto_deliver: bool = False


class MockWhatsAppProvider(WhatsAppProvider):
    """Deterministic simulated WhatsApp BSP supporting acceptance, receipts, and faults."""

    provider_name = "mock_whatsapp"
    supports_client_idempotency = True
    supports_delivery_receipts = True

    def __init__(
        self,
        clock: Clock | None = None,
        faults: MockMessagingFaultConfig | None = None,
    ) -> None:
        self._clock = clock or SystemClock()
        self.faults = faults or MockMessagingFaultConfig()
        self._lock = threading.Lock()
        self._transient_attempts: dict[str, int] = {}
        self._by_correlation: dict[str, dict[str, object]] = {}
        self._by_msg_id: dict[str, dict[str, object]] = {}
        self.dispatch_calls: list[str] = []

    def send_message(self, request: WhatsAppSendRequest) -> WhatsAppSendResult:
        with self._lock:
            self.dispatch_calls.append(request.client_correlation_id)

            existing = self._by_correlation.get(request.client_correlation_id)
            if existing is not None:
                status = str(existing["delivery_status"])
                return WhatsAppSendResult(
                    provider_name=self.provider_name,
                    accepted=status in {"ACCEPTED", "DELIVERED"},
                    delivered=status == "DELIVERED",
                    provider_message_id=str(existing["provider_message_id"]),
                    delivery_status="DELIVERED" if status == "DELIVERED" else "ACCEPTED",
                    accepted_at=existing["accepted_at"],  # type: ignore[arg-type]
                    delivered_at=existing["delivered_at"],  # type: ignore[arg-type]
                )

            if request.awb in self.faults.permanent_failure_awbs:
                raise MessagingPermanentError(
                    f"Recipient opted out or invalid WhatsApp account for {request.awb}",
                    error_code="131026_RECIPIENT_UNREACHABLE",
                )

            applies_transient = (
                self.faults.transient_failure_awbs is None
                or request.awb in self.faults.transient_failure_awbs
            )
            count = self._transient_attempts.get(request.client_correlation_id, 0)
            if applies_transient and count < self.faults.transient_failures_before_success:
                self._transient_attempts[request.client_correlation_id] = count + 1
                raise MessagingTransientError(
                    "Simulated WhatsApp BSP 503 temporary outage",
                    status_code=503,
                    retry_after=0.05,
                )

            now = self._clock.now()
            msg_id = f"wamid.mock.{uuid.uuid4().hex[:16]}"
            delivered = self.faults.auto_deliver
            record: dict[str, object] = {
                "provider_message_id": msg_id,
                "client_correlation_id": request.client_correlation_id,
                "awb": request.awb,
                "delivery_status": "DELIVERED" if delivered else "ACCEPTED",
                "accepted_at": now,
                "delivered_at": now if delivered else None,
                "updated_at": now,
                "error_code": None,
            }
            self._by_correlation[request.client_correlation_id] = record
            self._by_msg_id[msg_id] = record

            if request.awb in self.faults.timeout_after_accept_awbs:
                # Message WAS accepted remotely, but HTTP response timed out!
                self.faults.timeout_after_accept_awbs.discard(request.awb)
                raise MessagingAmbiguousError(
                    "Timeout reading WhatsApp BSP response after message acceptance"
                )

            return WhatsAppSendResult(
                provider_name=self.provider_name,
                accepted=True,
                delivered=delivered,
                provider_message_id=msg_id,
                delivery_status="DELIVERED" if delivered else "ACCEPTED",
                accepted_at=now,
                delivered_at=now if delivered else None,
            )

    def simulate_delivery_receipt(
        self, provider_message_id: str, *, delivered: bool = True, error_code: str | None = None
    ) -> WhatsAppReceiptDTO:
        with self._lock:
            rec = self._by_msg_id.get(provider_message_id)
            if rec is None:
                raise ValueError(f"Unknown mock provider_message_id {provider_message_id}")
            now = self._clock.now()
            if delivered:
                rec["delivery_status"] = "DELIVERED"
                rec["delivered_at"] = now
            else:
                rec["delivery_status"] = "FAILED"
                rec["error_code"] = error_code or "131047_DELIVERY_FAILED"
            rec["updated_at"] = now
            return WhatsAppReceiptDTO(
                provider_message_id=provider_message_id,
                client_correlation_id=str(rec["client_correlation_id"]),
                delivery_status="DELIVERED" if delivered else "FAILED",
                error_code=rec["error_code"],  # type: ignore[arg-type]
                updated_at=now,
            )

    def lookup_message_status(
        self,
        *,
        provider_message_id: str | None = None,
        client_correlation_id: str | None = None,
    ) -> WhatsAppReceiptDTO | None:
        with self._lock:
            rec: dict[str, object] | None = None
            if provider_message_id:
                rec = self._by_msg_id.get(provider_message_id)
            elif client_correlation_id:
                rec = self._by_correlation.get(client_correlation_id)
            if rec is None:
                return None
            status = str(rec["delivery_status"])
            return WhatsAppReceiptDTO(
                provider_message_id=str(rec["provider_message_id"]),
                client_correlation_id=str(rec["client_correlation_id"]),
                delivery_status=status,  # type: ignore[arg-type]
                error_code=rec.get("error_code"),  # type: ignore[arg-type]
                updated_at=rec["updated_at"],  # type: ignore[arg-type]
            )
