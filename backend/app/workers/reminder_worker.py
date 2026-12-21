from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import Clock, SystemClock
from app.models.entities import Conversation, Shipment
from app.models.enums import ConversationState, TimelineActor
from app.services.conversation_service import ConversationService


@dataclass(frozen=True)
class ReminderRunResult:
    evaluated: int
    reminders_sent: int
    handed_to_ops: int


class ReminderWorker:
    """Enforces one-reminder + ops-handover for silent conversations in Asia/Kolkata."""

    def __init__(
        self,
        conversation_service: ConversationService,
        clock: Clock | None = None,
        silence_minutes: int = 15,
    ) -> None:
        self._conv_svc = conversation_service
        self._clock = clock or SystemClock()
        self._silence_minutes = silence_minutes

    def run_once(self, db: Session, batch_limit: int = 100) -> ReminderRunResult:
        cutoff = self._clock.now() - timedelta(minutes=self._silence_minutes)
        candidates = db.scalars(
            select(Conversation)
            .join(Shipment, Shipment.id == Conversation.shipment_id)
            .where(
                Conversation.human_takeover.is_(False),
                Shipment.opted_out.is_(False),
                Conversation.state.in_(
                    [
                        ConversationState.CONTACTED,
                        ConversationState.COLLECTING_INFO,
                        ConversationState.AWAITING_CONFIRMATION,
                    ]
                ),
                Conversation.last_outbound_at.is_not(None),
                Conversation.last_outbound_at <= cutoff,
            )
            .order_by(Conversation.last_outbound_at.asc())
            .limit(batch_limit)
        ).all()

        evaluated = 0
        reminders_sent = 0
        handed_to_ops = 0

        for conv in candidates:
            # Skip if customer already replied after our last outbound message
            if (
                conv.last_customer_message_at is not None
                and conv.last_outbound_at is not None
                and conv.last_customer_message_at >= conv.last_outbound_at
            ):
                continue

            evaluated += 1
            out = self._conv_svc.handle_no_response(
                db=db,
                conversation_id=conv.id,
                actor=TimelineActor.WORKER,
            )
            if out.reminder_sent:
                reminders_sent += 1
            if out.handed_to_ops:
                handed_to_ops += 1

        return ReminderRunResult(
            evaluated=evaluated,
            reminders_sent=reminders_sent,
            handed_to_ops=handed_to_ops,
        )
