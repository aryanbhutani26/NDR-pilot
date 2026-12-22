import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.enums import (
    ConversationState,
    MessageSender,
    NdrReasonCode,
    OutreachJobStatus,
    ShipmentStatus,
    TimelineActor,
    TmsOperationStatus,
    TmsOperationType,
)


def _sa_enum(enum_cls: type) -> SAEnum:
    return SAEnum(enum_cls, native_enum=False, length=64)


class BrandConfig(Base):
    """Per-brand configuration for tone, languages, enabled actions, and escalation."""

    __tablename__ = "brand_configs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tone: Mapped[str] = mapped_column(String(64), nullable=False, default="empathetic_concise")
    default_language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    supported_languages: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=lambda: ["en", "hi", "hinglish", "ta"]
    )
    enabled_actions: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: ["reattempt", "address_update", "prepaid", "rto", "opt_out"],
    )
    templates: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    escalation_rules: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    reminder_policy: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=lambda: {"max_reminders": 1, "silence_minutes": 15}
    )
    restrictions: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Shipment(Base):
    """Canonical shipment state with protected PII fields and delivery outcome tracking."""

    __tablename__ = "shipments"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    awb: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    brand: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    payment_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="COD")
    cod_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Protected backend PII storage; masked/hashed derivatives are used in logs & metrics
    customer_name: Mapped[str] = mapped_column(String(256), nullable=False)
    customer_phone: Mapped[str] = mapped_column(String(32), nullable=False)
    customer_phone_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    customer_phone_masked: Mapped[str] = mapped_column(String(32), nullable=False)
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)

    address_line1: Mapped[str] = mapped_column(Text, nullable=False)
    address_landmark: Mapped[str | None] = mapped_column(String(256), nullable=True)
    address_city: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    address_pincode: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)

    current_status: Mapped[ShipmentStatus] = mapped_column(
        _sa_enum(ShipmentStatus), nullable=False, default=ShipmentStatus.NDR_OPEN, index=True
    )
    opted_out: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reattempt_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    reattempt_slot: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payment_link_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    ndr_events: Mapped[list["NdrEvent"]] = relationship(back_populates="shipment")
    conversations: Mapped[list["Conversation"]] = relationship(back_populates="shipment")
    tms_operations: Mapped[list["TmsOperation"]] = relationship(back_populates="shipment")
    timeline_events: Mapped[list["ShipmentTimelineEvent"]] = relationship(back_populates="shipment")


class NdrEvent(Base):
    """Ingested NDR event with 30-minute NDR-to-first-contact SLA tracking."""

    __tablename__ = "ndr_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ndr_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shipments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    reason_code: Mapped[NdrReasonCode] = mapped_column(
        _sa_enum(NdrReasonCode), nullable=False, index=True
    )
    courier_remark: Mapped[str] = mapped_column(Text, nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    first_contacted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sla_breached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    shipment: Mapped["Shipment"] = relationship(back_populates="ndr_events")
    conversations: Mapped[list["Conversation"]] = relationship(back_populates="ndr_event")


class Conversation(Base):
    """Deterministic conversation workflow state, human takeover lock, and unit cost tracking."""

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shipments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ndr_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ndr_events.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    state: Mapped[ConversationState] = mapped_column(
        _sa_enum(ConversationState), nullable=False, default=ConversationState.INIT, index=True
    )
    detected_language: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    active_intent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    collected_entities: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    brand_policy_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    reminder_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reminder_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_outbound_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_customer_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    human_takeover: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    assigned_operator: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_eval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    cost_inr: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, default=Decimal("0.0000")
    )
    cost_source: Mapped[str] = mapped_column(String(32), nullable=False, default="mock")
    llm_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        CheckConstraint(
            "reminder_count >= 0 AND reminder_count <= 1",
            name="ck_conversations_max_one_reminder",
        ),
        Index(
            "uq_conversations_non_eval_ndr_event",
            "ndr_event_id",
            unique=True,
            postgresql_where=text("is_eval = false"),
        ),
    )

    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    shipment: Mapped["Shipment"] = relationship(back_populates="conversations")
    ndr_event: Mapped["NdrEvent"] = relationship(back_populates="conversations")
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", order_by="Message.created_at"
    )


class Message(Base):
    """Conversation messages across customer, agent, operator, and system."""

    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sender: Mapped[MessageSender] = mapped_column(_sa_enum(MessageSender), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    redacted_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )
    delivery_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="DB_ONLY", server_default="DB_ONLY"
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


class TmsOperation(Base):
    """Durable transactional ledger for idempotent TMS write-back and reconciliation."""

    __tablename__ = "tms_operations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    idempotency_key: Mapped[str] = mapped_column(
        String(128), unique=True, nullable=False, index=True
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shipments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    operation_type: Mapped[TmsOperationType] = mapped_column(
        _sa_enum(TmsOperationType), nullable=False, index=True
    )
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    pre_state: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[TmsOperationStatus] = mapped_column(
        _sa_enum(TmsOperationStatus), nullable=False, default=TmsOperationStatus.PENDING, index=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tms_operation_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    response_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    shipment: Mapped["Shipment"] = relationship(back_populates="tms_operations")

    __table_args__ = (
        Index(
            "uq_tms_ops_no_duplicate_active",
            "shipment_id",
            "operation_type",
            unique=True,
            postgresql_where=text("status IN ('PENDING', 'IN_FLIGHT', 'AMBIGUOUS')"),
        ),
    )


class ShipmentTimelineEvent(Base):
    """Append-only operational timeline for each shipment."""

    __tablename__ = "shipment_timeline"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shipments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor: Mapped[TimelineActor] = mapped_column(_sa_enum(TimelineActor), nullable=False)
    operation_ref: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )

    shipment: Mapped["Shipment"] = relationship(back_populates="timeline_events")


class AuditLog(Base):
    """Immutable audit trail for human operator and automated compliance actions."""

    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )


class PollingCheckpoint(Base):
    """Durable checkpoint and lease lock for background NDR polling workers."""

    __tablename__ = "polling_checkpoints"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="IDLE")
    last_completed_page: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_ndr_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    total_events_ingested: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lock_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class CustomerOptOut(Base):
    """Customer-global opt-out registry keyed by non-PII SHA-256 phone hash."""

    __tablename__ = "customer_opt_outs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    customer_phone_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    source_awb: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str] = mapped_column(String(128), nullable=False, default="CUSTOMER_STOP")
    tms_operation_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    opted_out_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OutreachJob(Base):
    """Durable outbox and dispatcher state for initial NDR customer outreach."""

    __tablename__ = "outreach_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    idempotency_key: Mapped[str] = mapped_column(
        String(128), unique=True, nullable=False, index=True
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shipments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ndr_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ndr_events.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    brand: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    status: Mapped[OutreachJobStatus] = mapped_column(
        _sa_enum(OutreachJobStatus),
        nullable=False,
        default=OutreachJobStatus.PENDING,
        index=True,
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    locked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lock_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )
    delivery_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="PENDING", server_default="PENDING"
    )
    skip_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
