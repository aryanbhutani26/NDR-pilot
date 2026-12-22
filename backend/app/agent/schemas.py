import uuid
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.models.enums import ConversationState


class WorkflowDecision(BaseModel):
    """Deterministic state transition and side-effect directive produced by the policy engine."""

    next_state: ConversationState
    language: Literal["en", "hi", "hinglish", "ta"]
    active_intent: str | None = None
    collected_entities: dict[str, str | int | None] = Field(default_factory=dict)
    pending_action: Literal["reattempt", "address_update", "prepaid", "rto", "opt_out"] | None = (
        None
    )
    execute_action: bool = False
    reply_key: str
    reply_params: dict[str, str] = Field(default_factory=dict)
    escalate_reason: str | None = None
    timeline_events: list[tuple[str, str]] = Field(default_factory=list)


class AgentTurnOutput(BaseModel):
    """Structured result of processing an inbound customer turn or lifecycle event."""

    conversation_id: uuid.UUID
    awb: str
    state: ConversationState
    language: str
    messages: list[str]
    action_executed: str | None = None
    tms_verified: bool = False
    human_takeover: bool = False
    opted_out: bool = False
    already_existed: bool = False
    delivery_status: str = "DB_ONLY"
    provider_message_id: str | None = None
    cost_inr: Decimal = Decimal("0.0000")


class ReminderOutput(BaseModel):
    conversation_id: uuid.UUID
    state: ConversationState
    reminder_sent: bool
    handed_to_ops: bool
    messages: list[str] = Field(default_factory=list)
