import json
import random
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.core.clock import Clock, SystemClock, validate_reattempt_date
from app.integrations.tms.base import (
    AddressDTO,
    AddressUpdateRequest,
    NDREventDTO,
    OptOutRequest,
    PaginatedNDREvents,
    PaymentLinkRequest,
    PincodeCheckDTO,
    ReattemptRequest,
    RTORequest,
    ShipmentDTO,
    TMSAdapter,
    TMSAmbiguousWriteError,
    TMSDuplicateOperationError,
    TMSNotFoundError,
    TMSOperationResult,
    TMSRateLimitError,
    TMSTransientError,
    TMSValidationError,
)

MAX_PAGE_SIZE = 50
_PINCODE_RE = re.compile(r"^[1-9]\d{5}$")

# Valid pincodes observed in sample_conversations.jsonl plus common metro pincodes
_EXTRA_SERVICEABLE_PINCODES: dict[str, str] = {
    "110016": "Delhi",
    "226010": "Lucknow",
    "400021": "Mumbai",
    "411021": "Pune",
    "500032": "Hyderabad",
    "560038": "Bengaluru",
    "600020": "Chennai",
    "641012": "Coimbatore",
    "800012": "Patna",
}


@dataclass
class MockFaultConfig:
    """Configurable TMS failure simulation parameters."""

    rate_limit_per_min: int = 30
    http_500_probability: float = 0.0
    lost_write_probability: float = 0.0
    dropped_webhook_probability: float = 0.0
    fail_next_reads_500: int = 0
    fail_next_writes_500: int = 0
    lose_next_write_responses: int = 0
    lose_next_writes_before_commit: int = 0
    rng_seed: int = 42
    _rng: random.Random = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.rng_seed)


class MockTMSClient(TMSAdapter):
    """In-memory Mock TMS faithfully simulating Dellivery's legacy TMS behavior.

    Features:
    - Seeded from delivery_pack_v1/ndr_events.jsonl (2,000 events)
    - Paginated NDR feed (max 50 items/page)
    - Per-API-key rate limit (30 req/min)
    - Intermittent HTTP 500s, dropped webhooks, and lost write responses
    - Idempotency-Key deduplication & duplicate-reattempt prevention
    - Simulated operation lookup & delivery outcome confirmation
    """

    def __init__(
        self,
        dataset_path: str | Path | None = None,
        events: list[NDREventDTO] | None = None,
        fault_config: MockFaultConfig | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._clock: Clock = clock or SystemClock()
        self._faults = fault_config or MockFaultConfig()
        self._rate_windows: dict[str, deque[float]] = {}
        self._time_fn = time.monotonic

        self._events: list[NDREventDTO] = []
        self._shipments: dict[str, ShipmentDTO] = {}
        self._serviceable_pincodes: dict[str, str] = dict(_EXTRA_SERVICEABLE_PINCODES)
        self._idempotency_store: dict[str, TMSOperationResult] = {}
        self._webhook_queue: deque[NDREventDTO] = deque()

        if events is not None:
            self._seed_events(events)
        elif dataset_path is not None:
            self._load_dataset(Path(dataset_path))

    @property
    def faults(self) -> MockFaultConfig:
        return self._faults

    def set_time_fn(self, fn: callable) -> None:
        """Allow deterministic time injection for rate-limit unit tests."""
        self._time_fn = fn

    def _load_dataset(self, path: Path) -> None:
        if not path.exists():
            raise FileNotFoundError(f"NDR dataset not found at {path}")
        loaded: list[NDREventDTO] = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                loaded.append(NDREventDTO.model_validate(json.loads(line)))
        self._seed_events(loaded)

    def _seed_events(self, events: list[NDREventDTO]) -> None:
        with self._lock:
            self._events = list(events)
            self._shipments.clear()
            for ev in self._events:
                self._serviceable_pincodes.setdefault(ev.address.pincode, ev.address.city)
                self._shipments[ev.awb] = ShipmentDTO(
                    awb=ev.awb,
                    brand=ev.brand,
                    payment_mode=ev.payment_mode,
                    cod_amount=ev.cod_amount,
                    customer=ev.customer,
                    address=AddressDTO(
                        line1=ev.address.line1,
                        city=ev.address.city,
                        pincode=ev.address.pincode,
                        landmark=ev.address.landmark,
                    ),
                    items=ev.items,
                    status="NDR_OPEN",
                    latest_ndr_id=ev.ndr_id,
                    latest_reason_code=ev.reason_code,
                )
                if self._faults._rng.random() >= self._faults.dropped_webhook_probability:
                    self._webhook_queue.append(ev)

    def pop_pending_webhooks(self) -> list[NDREventDTO]:
        """Drain simulated webhook deliveries (some may be dropped per fault config)."""
        with self._lock:
            items = list(self._webhook_queue)
            self._webhook_queue.clear()
            return items

    def _enforce_rate_limit(self, api_key: str) -> None:
        if not api_key or not api_key.strip():
            raise TMSValidationError("Missing TMS API key")
        now = self._time_fn()
        window = self._rate_windows.setdefault(api_key, deque())
        while window and now - window[0] >= 60.0:
            window.popleft()
        if len(window) >= self._faults.rate_limit_per_min:
            retry_after = max(0.1, 60.0 - (now - window[0]))
            raise TMSRateLimitError(
                f"Rate limit of {self._faults.rate_limit_per_min} req/min exceeded",
                retry_after=retry_after,
            )
        window.append(now)

    def _maybe_inject_read_500(self) -> None:
        if self._faults.fail_next_reads_500 > 0:
            self._faults.fail_next_reads_500 -= 1
            raise TMSTransientError("Simulated TMS HTTP 500 on read", status_code=500)
        if self._faults.http_500_probability > 0:
            if self._faults._rng.random() < self._faults.http_500_probability:
                raise TMSTransientError("Simulated intermittent TMS HTTP 500", status_code=500)

    def _maybe_inject_write_500(self) -> None:
        if self._faults.fail_next_writes_500 > 0:
            self._faults.fail_next_writes_500 -= 1
            raise TMSTransientError("Simulated TMS HTTP 500 before write commit", status_code=500)
        if self._faults.http_500_probability > 0:
            if self._faults._rng.random() < self._faults.http_500_probability:
                raise TMSTransientError("Simulated intermittent TMS HTTP 500", status_code=500)

    def _maybe_lose_write_before_commit(self) -> None:
        if self._faults.lose_next_writes_before_commit > 0:
            self._faults.lose_next_writes_before_commit -= 1
            raise TMSAmbiguousWriteError("Write request timed out before TMS commit")

    def _maybe_lose_write_response(self) -> None:
        if self._faults.lose_next_write_responses > 0:
            self._faults.lose_next_write_responses -= 1
            raise TMSAmbiguousWriteError("Write committed on TMS but HTTP response was lost")
        if self._faults.lost_write_probability > 0:
            if self._faults._rng.random() < self._faults.lost_write_probability:
                raise TMSAmbiguousWriteError("Write committed on TMS but HTTP response was lost")

    def list_ndr_events(
        self, api_key: str, page: int = 1, page_size: int = 50
    ) -> PaginatedNDREvents:
        with self._lock:
            self._enforce_rate_limit(api_key)
            self._maybe_inject_read_500()
            if page < 1:
                raise TMSValidationError("page must be >= 1")
            if page_size < 1 or page_size > MAX_PAGE_SIZE:
                raise TMSValidationError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")

            start = (page - 1) * page_size
            end = start + page_size
            slice_items = self._events[start:end]
            return PaginatedNDREvents(
                items=slice_items,
                page=page,
                page_size=page_size,
                total=len(self._events),
                has_next=end < len(self._events),
            )

    def get_shipment(self, api_key: str, awb: str) -> ShipmentDTO:
        with self._lock:
            self._enforce_rate_limit(api_key)
            self._maybe_inject_read_500()
            shipment = self._shipments.get(awb)
            if shipment is None:
                raise TMSNotFoundError(f"Shipment {awb} not found")
            return shipment.model_copy(deep=True)

    def get_ndr_by_awb(self, api_key: str, awb: str) -> NDREventDTO | None:
        with self._lock:
            self._enforce_rate_limit(api_key)
            self._maybe_inject_read_500()
            matching = [ev for ev in self._events if ev.awb == awb]
            if not matching:
                return None
            latest = max(matching, key=lambda ev: (ev.attempted_at, ev.attempt_no))
            return latest.model_copy(deep=True)

    def check_pincode(self, api_key: str, pincode: str) -> PincodeCheckDTO:
        with self._lock:
            self._enforce_rate_limit(api_key)
            self._maybe_inject_read_500()
            normalized = pincode.strip()
            if not _PINCODE_RE.match(normalized):
                return PincodeCheckDTO(
                    pincode=normalized,
                    serviceable=False,
                    reason="INVALID_PINCODE_FORMAT",
                )
            city = self._serviceable_pincodes.get(normalized)
            if city is None:
                return PincodeCheckDTO(
                    pincode=normalized,
                    serviceable=False,
                    reason="PINCODE_NOT_SERVICEABLE",
                )
            return PincodeCheckDTO(pincode=normalized, serviceable=True, city=city)

    def lookup_operation(self, api_key: str, idempotency_key: str) -> TMSOperationResult | None:
        """Mock-only operation lookup for simulating reconciliation when supported."""
        with self._lock:
            self._enforce_rate_limit(api_key)
            self._maybe_inject_read_500()
            existing = self._idempotency_store.get(idempotency_key)
            if existing is None:
                return None
            return existing.model_copy(update={"status": "REPLAYED"})

    def _require_idempotency_key(self, idempotency_key: str) -> str:
        if not idempotency_key or not idempotency_key.strip():
            raise TMSValidationError("Idempotency-Key header is required for write calls")
        return idempotency_key.strip()

    def _get_shipment_or_raise(self, awb: str) -> ShipmentDTO:
        shipment = self._shipments.get(awb)
        if shipment is None:
            raise TMSNotFoundError(f"Shipment {awb} not found")
        return shipment

    def schedule_reattempt(
        self, api_key: str, request: ReattemptRequest, idempotency_key: str
    ) -> TMSOperationResult:
        with self._lock:
            self._enforce_rate_limit(api_key)
            key = self._require_idempotency_key(idempotency_key)
            if key in self._idempotency_store:
                return self._idempotency_store[key].model_copy(update={"status": "REPLAYED"})

            self._maybe_inject_write_500()
            self._maybe_lose_write_before_commit()
            shipment = self._get_shipment_or_raise(request.awb)

            if shipment.opted_out:
                raise TMSValidationError("Cannot schedule reattempt for opted-out shipment")
            if shipment.status == "RTO_CONFIRMED":
                raise TMSDuplicateOperationError("Shipment already marked for RTO")
            if shipment.status == "REATTEMPT_SCHEDULED":
                raise TMSDuplicateOperationError(
                    f"Reattempt already booked for {request.awb}; duplicate booking rejected"
                )

            date_check = validate_reattempt_date(
                target_date=request.scheduled_date, clock=self._clock
            )
            if not date_check.valid:
                raise TMSValidationError(f"Invalid reattempt date: {date_check.reason}")

            shipment.status = "REATTEMPT_SCHEDULED"
            shipment.reattempt_date = request.scheduled_date
            shipment.reattempt_slot = request.slot

            result = TMSOperationResult(
                operation_ref=f"TMS-REATT-{uuid.uuid4().hex[:10].upper()}",
                idempotency_key=key,
                awb=request.awb,
                action="schedule_reattempt",
                status="SUCCESS",
                reattempt_date=request.scheduled_date,
                reattempt_slot=request.slot,
            )
            self._idempotency_store[key] = result
            self._maybe_lose_write_response()
            return result

    def update_address(
        self, api_key: str, request: AddressUpdateRequest, idempotency_key: str
    ) -> TMSOperationResult:
        with self._lock:
            self._enforce_rate_limit(api_key)
            key = self._require_idempotency_key(idempotency_key)
            if key in self._idempotency_store:
                return self._idempotency_store[key].model_copy(update={"status": "REPLAYED"})

            self._maybe_inject_write_500()
            self._maybe_lose_write_before_commit()
            shipment = self._get_shipment_or_raise(request.awb)

            if shipment.opted_out:
                raise TMSValidationError("Cannot update address for opted-out shipment")
            normalized_pin = request.pincode.strip()
            if (
                not _PINCODE_RE.match(normalized_pin)
                or normalized_pin not in self._serviceable_pincodes
            ):
                raise TMSValidationError(f"Unserviceable or invalid pincode: {request.pincode}")

            shipment.address.line1 = request.line1.strip()
            shipment.address.landmark = request.landmark.strip()
            shipment.address.pincode = normalized_pin
            shipment.address.city = self._serviceable_pincodes[normalized_pin]
            shipment.status = "ADDRESS_UPDATED"

            result = TMSOperationResult(
                operation_ref=f"TMS-ADDR-{uuid.uuid4().hex[:10].upper()}",
                idempotency_key=key,
                awb=request.awb,
                action="update_address",
                status="SUCCESS",
                updated_pincode=normalized_pin,
            )
            self._idempotency_store[key] = result
            self._maybe_lose_write_response()
            return result

    def create_payment_link(
        self, api_key: str, request: PaymentLinkRequest, idempotency_key: str
    ) -> TMSOperationResult:
        with self._lock:
            self._enforce_rate_limit(api_key)
            key = self._require_idempotency_key(idempotency_key)
            if key in self._idempotency_store:
                return self._idempotency_store[key].model_copy(update={"status": "REPLAYED"})

            self._maybe_inject_write_500()
            self._maybe_lose_write_before_commit()
            shipment = self._get_shipment_or_raise(request.awb)

            if shipment.payment_link_url:
                raise TMSDuplicateOperationError(
                    f"Payment link already created for {request.awb}"
                )

            link = f"https://pay.dellivery.mock/{request.awb}/{uuid.uuid4().hex[:8]}"
            shipment.payment_link_url = link
            shipment.status = "PREPAID_LINK_SENT"

            result = TMSOperationResult(
                operation_ref=f"TMS-PAY-{uuid.uuid4().hex[:10].upper()}",
                idempotency_key=key,
                awb=request.awb,
                action="create_payment_link",
                status="SUCCESS",
                payment_link_url=link,
            )
            self._idempotency_store[key] = result
            self._maybe_lose_write_response()
            return result

    def mark_rto(
        self, api_key: str, request: RTORequest, idempotency_key: str
    ) -> TMSOperationResult:
        with self._lock:
            self._enforce_rate_limit(api_key)
            key = self._require_idempotency_key(idempotency_key)
            if key in self._idempotency_store:
                return self._idempotency_store[key].model_copy(update={"status": "REPLAYED"})

            self._maybe_inject_write_500()
            self._maybe_lose_write_before_commit()
            shipment = self._get_shipment_or_raise(request.awb)

            if shipment.status == "RTO_CONFIRMED":
                raise TMSDuplicateOperationError(f"RTO already confirmed for {request.awb}")

            shipment.status = "RTO_CONFIRMED"
            result = TMSOperationResult(
                operation_ref=f"TMS-RTO-{uuid.uuid4().hex[:10].upper()}",
                idempotency_key=key,
                awb=request.awb,
                action="mark_rto",
                status="SUCCESS",
            )
            self._idempotency_store[key] = result
            self._maybe_lose_write_response()
            return result

    def opt_out(
        self, api_key: str, request: OptOutRequest, idempotency_key: str
    ) -> TMSOperationResult:
        with self._lock:
            self._enforce_rate_limit(api_key)
            key = self._require_idempotency_key(idempotency_key)
            if key in self._idempotency_store:
                return self._idempotency_store[key].model_copy(update={"status": "REPLAYED"})

            self._maybe_inject_write_500()
            self._maybe_lose_write_before_commit()
            shipment = self._get_shipment_or_raise(request.awb)

            shipment.opted_out = True
            shipment.status = "OPTED_OUT"
            result = TMSOperationResult(
                operation_ref=f"TMS-OPT-{uuid.uuid4().hex[:10].upper()}",
                idempotency_key=key,
                awb=request.awb,
                action="opt_out",
                status="SUCCESS",
            )
            self._idempotency_store[key] = result
            self._maybe_lose_write_response()
            return result

    def simulate_delivery_outcome(
        self, awb: str, delivered: bool, delivered_at: datetime | None = None
    ) -> ShipmentDTO:
        """Simulate delivery outcome so rescued metrics stay distinct from scheduled."""
        with self._lock:
            shipment = self._get_shipment_or_raise(awb)
            if delivered:
                shipment.status = "DELIVERED_RESCUED"
                shipment.delivered_at = delivered_at or self._clock.now()
            else:
                shipment.status = "RTO_CONFIRMED"
            return shipment.model_copy(deep=True)
