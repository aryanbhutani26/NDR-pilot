from abc import ABC, abstractmethod
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class TMSError(Exception):
    """Base exception for all TMS adapter errors."""


class TMSRateLimitError(TMSError):
    """Raised when TMS enforces the 30 req/min/key rate limit (HTTP 429)."""

    def __init__(self, message: str = "TMS rate limit exceeded", retry_after: float = 2.0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class TMSTransientError(TMSError):
    """Raised on retryable upstream failures such as HTTP 500/502/503."""

    def __init__(self, message: str = "TMS transient server error", status_code: int = 500) -> None:
        super().__init__(message)
        self.status_code = status_code


class TMSAmbiguousWriteError(TMSError):
    """Raised when a write request times out or loses response after dispatch."""


class TMSValidationError(TMSError):
    """Raised when TMS rejects invalid input such as an unserviceable pincode."""


class TMSDuplicateOperationError(TMSError):
    """Raised when a conflicting duplicate write is attempted on the same shipment."""


class TMSNotFoundError(TMSError):
    """Raised when the requested shipment or AWB does not exist in TMS."""


class CustomerDTO(BaseModel):
    name: str
    phone: str
    preferred_language: str | None = None


class AddressDTO(BaseModel):
    line1: str
    city: str
    pincode: str
    landmark: str | None = None


class ItemDTO(BaseModel):
    sku: str
    name: str
    qty: int


class NDREventDTO(BaseModel):
    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    courier_remark: str
    attempt_no: int
    attempted_at: datetime
    payment_mode: str
    cod_amount: int
    customer: CustomerDTO
    address: AddressDTO
    items: list[ItemDTO]


class PaginatedNDREvents(BaseModel):
    items: list[NDREventDTO]
    page: int
    page_size: int
    total: int
    has_next: bool


class ShipmentDTO(BaseModel):
    awb: str
    brand: str
    payment_mode: str
    cod_amount: int
    customer: CustomerDTO
    address: AddressDTO
    items: list[ItemDTO]
    status: str
    opted_out: bool = False
    reattempt_date: date | None = None
    reattempt_slot: Literal["morning", "afternoon", "evening"] | None = None
    payment_link_url: str | None = None
    delivered_at: datetime | None = None
    latest_ndr_id: str | None = None
    latest_reason_code: str | None = None


class PincodeCheckDTO(BaseModel):
    pincode: str
    serviceable: bool
    city: str | None = None
    reason: str | None = None


class ReattemptRequest(BaseModel):
    awb: str
    scheduled_date: date
    slot: Literal["morning", "afternoon", "evening"]
    notes: str | None = None


class AddressUpdateRequest(BaseModel):
    awb: str
    line1: str = Field(min_length=3)
    landmark: str = Field(min_length=2)
    pincode: str
    city: str | None = None


class PaymentLinkRequest(BaseModel):
    awb: str
    amount_inr: int = Field(gt=0)


class RTORequest(BaseModel):
    awb: str
    reason: str


class OptOutRequest(BaseModel):
    awb: str
    reason: str = "CUSTOMER_STOP"


class TMSOperationResult(BaseModel):
    operation_ref: str
    idempotency_key: str
    awb: str
    action: str
    status: Literal["SUCCESS", "REPLAYED"]
    reattempt_date: date | None = None
    reattempt_slot: str | None = None
    payment_link_url: str | None = None
    updated_pincode: str | None = None


class TMSAdapter(ABC):
    """Abstract interface separating business logic from mock or real TMS implementations."""

    @abstractmethod
    def list_ndr_events(
        self, api_key: str, page: int = 1, page_size: int = 50
    ) -> PaginatedNDREvents:
        """Fetch paginated NDR events (max 50 per page)."""

    @abstractmethod
    def get_shipment(self, api_key: str, awb: str) -> ShipmentDTO:
        """Retrieve authoritative current shipment state from TMS."""

    @abstractmethod
    def check_pincode(self, api_key: str, pincode: str) -> PincodeCheckDTO:
        """Validate whether a pincode is serviceable before updating an address."""

    @abstractmethod
    def schedule_reattempt(
        self, api_key: str, request: ReattemptRequest, idempotency_key: str
    ) -> TMSOperationResult:
        """Schedule a delivery reattempt with idempotency protection."""

    @abstractmethod
    def update_address(
        self, api_key: str, request: AddressUpdateRequest, idempotency_key: str
    ) -> TMSOperationResult:
        """Update shipment delivery address after pincode validation."""

    @abstractmethod
    def create_payment_link(
        self, api_key: str, request: PaymentLinkRequest, idempotency_key: str
    ) -> TMSOperationResult:
        """Generate a prepaid payment link for a COD shipment."""

    @abstractmethod
    def mark_rto(
        self, api_key: str, request: RTORequest, idempotency_key: str
    ) -> TMSOperationResult:
        """Confirm return-to-origin (RTO) in TMS."""

    @abstractmethod
    def opt_out(
        self, api_key: str, request: OptOutRequest, idempotency_key: str
    ) -> TMSOperationResult:
        """Record customer opt-out (STOP) in TMS."""
