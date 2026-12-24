import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field


# --- Mandatory Evaluation API Contracts (do not alter field names) ---
class EvalStartConversationRequest(BaseModel):
    awb: str = Field(min_length=1)
    tms_api_key: str = Field(min_length=1, repr=False)


class EvalMessageItem(BaseModel):
    text: str


class EvalStartConversationResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessageItem]


class EvalSendMessageRequest(BaseModel):
    text: str = Field(min_length=1)


class EvalSendMessageResponse(BaseModel):
    messages: list[EvalMessageItem]


# --- Operations Console API Contracts ---
class ShipmentSummaryDTO(BaseModel):
    awb: str
    brand: str
    payment_mode: str
    cod_amount: int
    customer_phone_masked: str
    preferred_language: str | None
    address_city: str
    address_pincode: str
    current_status: str
    opted_out: bool
    reattempt_date: date | None
    reattempt_slot: str | None
    delivered_at: datetime | None
    latest_reason_code: str | None = None
    latest_attempted_at: datetime | None = None
    sla_breached: bool | None = None


class PaginatedShipmentsResponse(BaseModel):
    items: list[ShipmentSummaryDTO]
    page: int
    page_size: int
    total: int
    has_next: bool


class TimelineEventDTO(BaseModel):
    id: uuid.UUID
    awb: str
    conversation_id: uuid.UUID | None
    event_type: str
    actor: str
    operation_ref: str | None
    summary: str
    metadata: dict[str, Any]
    created_at: datetime


class TmsOperationDTO(BaseModel):
    id: uuid.UUID
    idempotency_key: str
    awb: str
    operation_type: str
    status: str
    attempt_count: int
    tms_operation_ref: str | None
    last_error: str | None
    verified_at: datetime | None
    created_at: datetime


class MessageDTO(BaseModel):
    id: uuid.UUID
    sender: str
    content: str
    language: str | None
    created_at: datetime


class ConversationSummaryDTO(BaseModel):
    id: uuid.UUID
    awb: str
    brand: str | None = None
    reason_code: str | None = None
    state: str
    detected_language: str | None
    active_intent: str | None
    reminder_count: int
    human_takeover: bool
    assigned_operator: str | None
    cost_inr: Decimal
    cost_source: str
    updated_at: datetime


class PaginatedConversationsResponse(BaseModel):
    items: list[ConversationSummaryDTO]
    page: int
    page_size: int
    total: int
    has_next: bool


class ConversationDetailResponse(BaseModel):
    conversation: ConversationSummaryDTO
    shipment: ShipmentSummaryDTO
    messages: list[MessageDTO]
    operations: list[TmsOperationDTO]
    timeline: list[TimelineEventDTO]


class ShipmentDetailResponse(BaseModel):
    shipment: ShipmentSummaryDTO
    operations: list[TmsOperationDTO]
    timeline: list[TimelineEventDTO]
    conversations: list[ConversationSummaryDTO]


class OperatorActionRequest(BaseModel):
    operator_id: str = Field(min_length=1, max_length=128)


class OperatorReplyRequest(BaseModel):
    operator_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1)


class DeliveryOutcomeRequest(BaseModel):
    delivered: bool


class OpsMetricsResponse(BaseModel):
    total_ndr_events: int
    total_shipments: int
    contacted_count: int
    responded_count: int
    resolved_count: int
    reattempt_scheduled_count: int
    rescued_delivered_count: int
    rto_count: int
    opted_out_count: int
    human_review_count: int
    ndrs_ingested_count: int = 0
    eligible_for_outreach_count: int = 0
    outreach_queued_count: int = 0
    outreach_attempted_count: int = 0
    whatsapp_accepted_count: int = 0
    whatsapp_delivered_count: int = 0
    db_only_outreach_count: int = 0
    contact_rate: float
    response_rate: float
    resolution_rate: float
    rto_rate: float
    reattempt_delivery_success_rate: float
    sla_within_30m_rate: float
    median_resolution_minutes: float | None
    total_cost_inr: Decimal
    llm_cost_inr: Decimal = Decimal("0.0000")
    verified_messaging_cost_inr: Decimal = Decimal("0.0000")
    simulated_db_only_cost_inr: Decimal = Decimal("0.0000")
    cost_per_rescued_inr: Decimal | None
    cost_alert_threshold_inr: Decimal
    cost_threshold_exceeded: bool
    cost_by_source: dict[str, Decimal]
    language_breakdown: dict[str, int]
    reason_breakdown: dict[str, int]
    ambiguous_operations_count: int
    failed_operations_count: int


class OpsOutreachRunRequest(BaseModel):
    dry_run: bool = True
    batch_size: int = Field(default=20, ge=1, le=100)
    brand: str | None = Field(default=None, max_length=128)
    eligible_only: bool = True


class OpsOutreachRunResponse(BaseModel):
    dry_run: bool
    candidates_found: int
    eligible_candidates: int
    ineligible_candidates: int
    skipped_by_reason: dict[str, int]
    jobs_created: int
    already_contacted: int
    already_queued: int
    stale_superseded_events: int
    potential_duplicate_customer_contacts: int
    dispatched_count: int
    db_only_count: int
    provider_accepted_count: int
    delivered_count: int
    ambiguous_count: int
    provider_failures: int


class OutreachJobDTO(BaseModel):
    id: uuid.UUID
    idempotency_key: str
    awb: str
    brand: str
    status: str
    delivery_status: str
    attempt_count: int
    provider_name: str | None
    provider_message_id: str | None
    skip_reason: str | None
    last_error: str | None
    accepted_at: datetime | None
    delivered_at: datetime | None
    created_at: datetime


class WorkerStatusResponse(BaseModel):
    poller_status: str
    last_completed_page: int
    last_ndr_id: str | None
    total_events_ingested: int
    last_run_completed_at: datetime | None
    last_error: str | None
    ambiguous_operations_count: int
    failed_operations_count: int
    eligible_reminders_count: int


class OpsSessionLoginRequest(BaseModel):
    operator_id: str = Field(min_length=1, max_length=128)
    token: str = Field(min_length=1, max_length=512)


class OpsSessionResponse(BaseModel):
    authenticated: bool
    operator_id: str | None = None
    role: Literal["operator", "reviewer"] | None = None


class ReviewerDemoConfigResponse(BaseModel):
    enabled: bool
    operator_id: str
    passcode_configured: bool
    restricted_actions: list[str]
