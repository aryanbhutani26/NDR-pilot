from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import Clock, SystemClock
from app.models.entities import Conversation, Shipment, ShipmentTimelineEvent, TmsOperation
from app.models.enums import ConversationState, TimelineActor, TmsOperationStatus
from app.services.tms_service import ReliableTMSService


@dataclass(frozen=True)
class ReconciliationRunResult:
    checked: int
    verified: int
    still_ambiguous: int


class ReconciliationWorker:
    """Background worker that resolves AMBIGUOUS TMS ledger entries safely."""

    def __init__(
        self,
        tms_service: ReliableTMSService,
        clock: Clock | None = None,
    ) -> None:
        self._tms = tms_service
        self._clock = clock or SystemClock()

    def run_once(self, db: Session, api_key: str, batch_limit: int = 50) -> ReconciliationRunResult:
        ops = db.scalars(
            select(TmsOperation)
            .where(TmsOperation.status == TmsOperationStatus.AMBIGUOUS)
            .order_by(TmsOperation.created_at.asc())
            .with_for_update(skip_locked=True)
            .limit(batch_limit)
        ).all()

        checked = 0
        verified = 0
        still_ambiguous = 0

        for op in ops:
            checked += 1
            res = self._tms.reconcile_operation(
                db=db, op=op, api_key=api_key, actor=TimelineActor.WORKER
            )
            if res.verified:
                verified += 1
                if op.conversation_id is not None:
                    conv = db.get(Conversation, op.conversation_id)
                    if conv is not None and not conv.assigned_operator:
                        conv.state = ConversationState.RESOLVED
                        conv.human_takeover = False
                        conv.resolved_at = self._clock.now()
                        db.add(
                            ShipmentTimelineEvent(
                                shipment_id=op.shipment_id,
                                awb=op.awb,
                                conversation_id=conv.id,
                                event_type="CONVERSATION_RECONCILED_RESOLVED",
                                actor=TimelineActor.WORKER,
                                operation_ref=op.tms_operation_ref,
                                summary=(
                                    f"Reconciled {op.operation_type.value}; conversation resolved"
                                ),
                            )
                        )
                        db.commit()
            else:
                still_ambiguous += 1
                if op.conversation_id is not None:
                    conv = db.get(Conversation, op.conversation_id)
                    shipment = db.get(Shipment, op.shipment_id)
                    if conv is not None and conv.state != ConversationState.HUMAN_REVIEW:
                        conv.state = ConversationState.HUMAN_REVIEW
                        conv.human_takeover = True
                    if shipment is not None:
                        db.commit()

        return ReconciliationRunResult(
            checked=checked,
            verified=verified,
            still_ambiguous=still_ambiguous,
        )
