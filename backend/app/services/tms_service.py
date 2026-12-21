import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock, SystemClock
from app.core.logging import get_logger
from app.core.pii import hash_secret, mask_phone, sanitize_dict, sanitize_exception_message
from app.integrations.tms.base import (
    AddressUpdateRequest,
    NDREventDTO,
    OptOutRequest,
    PaymentLinkRequest,
    PincodeCheckDTO,
    ReattemptRequest,
    RTORequest,
    ShipmentDTO,
    TMSAdapter,
    TMSAmbiguousWriteError,
    TMSDuplicateOperationError,
    TMSError,
    TMSOperationResult,
    TMSRateLimitError,
    TMSTransientError,
    TMSValidationError,
)
from app.integrations.tms.rate_limiter import RateLimiter
from app.models.entities import (
    NdrEvent,
    Shipment,
    ShipmentTimelineEvent,
    TmsOperation,
)
from app.models.enums import (
    NdrReasonCode,
    ShipmentStatus,
    TimelineActor,
    TmsOperationStatus,
    TmsOperationType,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class IngestionSummary:
    pages_fetched: int
    events_seen: int
    events_created: int
    shipments_upserted: int


@dataclass(frozen=True)
class OperationExecutionResult:
    verified: bool
    replayed: bool
    requires_human_review: bool
    operation: TmsOperation
    result: TMSOperationResult | None = None
    error: str | None = None


def _address_fingerprint(line1: str, landmark: str | None, pincode: str) -> str:
    canonical = f"{line1.strip().lower()}|{(landmark or '').strip().lower()}|{pincode.strip()}"
    return hash_secret(canonical)


def _snapshot_local_shipment(shipment: Shipment) -> dict[str, Any]:
    return {
        "status": shipment.current_status.value,
        "reattempt_date": str(shipment.reattempt_date) if shipment.reattempt_date else None,
        "reattempt_slot": shipment.reattempt_slot,
        "address_pincode": shipment.address_pincode,
        "address_fingerprint": _address_fingerprint(
            shipment.address_line1, shipment.address_landmark, shipment.address_pincode
        ),
        "payment_link_url": shipment.payment_link_url,
        "opted_out": shipment.opted_out,
    }


def _snapshot_remote_shipment(remote: ShipmentDTO) -> dict[str, Any]:
    return {
        "status": remote.status,
        "reattempt_date": str(remote.reattempt_date) if remote.reattempt_date else None,
        "reattempt_slot": remote.reattempt_slot,
        "address_pincode": remote.address.pincode,
        "address_fingerprint": _address_fingerprint(
            remote.address.line1, remote.address.landmark, remote.address.pincode
        ),
        "payment_link_url": remote.payment_link_url,
        "opted_out": remote.opted_out,
    }


class ReliableTMSService:
    """Durable, idempotent, rate-limited orchestration over any TMSAdapter."""

    def __init__(
        self,
        adapter: TMSAdapter,
        rate_limiter: RateLimiter,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.2,
        clock: Clock | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self._adapter = adapter
        self._rate_limiter = rate_limiter
        self._max_retries = max_retries
        self._base_backoff = base_backoff_seconds
        self._clock = clock or SystemClock()
        self._sleep_fn = sleep_fn
        self._rng = rng or random.Random(42)

    def _call_with_retry(self, api_key: str, fn: Callable[[], Any]) -> Any:
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            self._rate_limiter.acquire(api_key)
            try:
                return fn()
            except TMSRateLimitError as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    raise
                delay = max(0.01, exc.retry_after)
                logger.warning(
                    "TMS rate limit hit; backing off %.2fs (attempt %d)",
                    delay,
                    attempt + 1,
                )
                self._sleep_fn(delay)
            except TMSTransientError as exc:
                last_exc = exc
                if attempt >= self._max_retries:
                    raise
                jitter = self._rng.uniform(0.0, self._base_backoff * 0.25)
                delay = (self._base_backoff * (2**attempt)) + jitter
                logger.warning(
                    "TMS transient %s error; retrying in %.2fs (attempt %d)",
                    exc.status_code,
                    delay,
                    attempt + 1,
                )
                self._sleep_fn(delay)
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Unreachable retry loop exit")

    def ingest_all_ndr_events(
        self,
        db: Session,
        api_key: str,
        page_size: int = 50,
    ) -> IngestionSummary:
        """Poll all paginated NDR event pages and persist shipments + events idempotently."""
        page = 1
        pages_fetched = 0
        events_seen = 0
        events_created = 0
        shipments_upserted = 0

        while True:
            batch = self._call_with_retry(
                api_key,
                lambda p=page: self._adapter.list_ndr_events(api_key, page=p, page_size=page_size),
            )
            pages_fetched += 1
            for dto in batch.items:
                events_seen += 1
                created_ev, upserted_ship = self._persist_ndr_event(db, dto)
                if created_ev:
                    events_created += 1
                if upserted_ship:
                    shipments_upserted += 1
            db.commit()
            if not batch.has_next:
                break
            page += 1

        logger.info(
            "NDR ingestion complete: pages=%d seen=%d created=%d",
            pages_fetched,
            events_seen,
            events_created,
        )
        return IngestionSummary(
            pages_fetched=pages_fetched,
            events_seen=events_seen,
            events_created=events_created,
            shipments_upserted=shipments_upserted,
        )

    def _persist_ndr_event(self, db: Session, dto: NDREventDTO) -> tuple[bool, bool]:
        shipment = db.scalar(select(Shipment).where(Shipment.awb == dto.awb))
        upserted_ship = False
        if shipment is None:
            try:
                with db.begin_nested():
                    shipment = Shipment(
                        awb=dto.awb,
                        brand=dto.brand,
                        payment_mode=dto.payment_mode,
                        cod_amount=dto.cod_amount,
                        customer_name=dto.customer.name,
                        customer_phone=dto.customer.phone,
                        customer_phone_hash=hash_secret(dto.customer.phone),
                        customer_phone_masked=mask_phone(dto.customer.phone),
                        preferred_language=dto.customer.preferred_language,
                        address_line1=dto.address.line1,
                        address_landmark=dto.address.landmark,
                        address_city=dto.address.city,
                        address_pincode=dto.address.pincode,
                        items=[item.model_dump() for item in dto.items],
                        current_status=ShipmentStatus.NDR_OPEN,
                    )
                    db.add(shipment)
                    db.flush()
                upserted_ship = True
            except IntegrityError:
                shipment = db.scalar(select(Shipment).where(Shipment.awb == dto.awb))
                if shipment is None:
                    raise

        existing_event = db.scalar(select(NdrEvent).where(NdrEvent.ndr_id == dto.ndr_id))
        if existing_event is not None:
            return False, upserted_ship

        try:
            with db.begin_nested():
                ndr_event = NdrEvent(
                    ndr_id=dto.ndr_id,
                    shipment_id=shipment.id,
                    awb=dto.awb,
                    reason_code=NdrReasonCode(dto.reason_code),
                    courier_remark=dto.courier_remark,
                    attempt_no=dto.attempt_no,
                    attempted_at=dto.attempted_at,
                )
                db.add(ndr_event)
                db.add(
                    ShipmentTimelineEvent(
                        shipment_id=shipment.id,
                        awb=dto.awb,
                        event_type="NDR_INGESTED",
                        actor=TimelineActor.TMS,
                        summary=(
                            f"NDR {dto.ndr_id} ingested ({dto.reason_code}, "
                            f"attempt #{dto.attempt_no})"
                        ),
                        metadata_json={"ndr_id": dto.ndr_id, "reason_code": dto.reason_code},
                    )
                )
                db.flush()
            return True, upserted_ship
        except IntegrityError:
            return False, upserted_ship

    def check_pincode(self, api_key: str, pincode: str) -> PincodeCheckDTO:
        return self._call_with_retry(
            api_key, lambda: self._adapter.check_pincode(api_key, pincode)
        )

    def get_shipment_from_tms(self, api_key: str, awb: str) -> ShipmentDTO:
        return self._call_with_retry(api_key, lambda: self._adapter.get_shipment(api_key, awb))

    def get_latest_ndr_for_awb(self, api_key: str, awb: str) -> NDREventDTO | None:
        lookup_fn = getattr(self._adapter, "get_ndr_by_awb", None)
        if not callable(lookup_fn):
            return None
        return self._call_with_retry(api_key, lambda: lookup_fn(api_key, awb))

    def schedule_reattempt(
        self,
        db: Session,
        api_key: str,
        awb: str,
        scheduled_date: date,
        slot: str,
        idempotency_key: str,
        conversation_id: uuid.UUID | None = None,
        notes: str | None = None,
    ) -> OperationExecutionResult:
        req = ReattemptRequest(awb=awb, scheduled_date=scheduled_date, slot=slot, notes=notes)
        return self._execute_operation(
            db=db,
            api_key=api_key,
            awb=awb,
            op_type=TmsOperationType.SCHEDULE_REATTEMPT,
            idempotency_key=idempotency_key,
            request_payload=req.model_dump(mode="json"),
            target_fingerprint="",
            conversation_id=conversation_id,
            call_fn=lambda: self._adapter.schedule_reattempt(api_key, req, idempotency_key),
        )

    def update_address(
        self,
        db: Session,
        api_key: str,
        awb: str,
        line1: str,
        landmark: str,
        pincode: str,
        idempotency_key: str,
        conversation_id: uuid.UUID | None = None,
    ) -> OperationExecutionResult:
        pin_check = self.check_pincode(api_key, pincode)
        if not pin_check.serviceable:
            raise TMSValidationError(f"Pincode {pincode} is not serviceable ({pin_check.reason})")
        req = AddressUpdateRequest(awb=awb, line1=line1, landmark=landmark, pincode=pincode)
        return self._execute_operation(
            db=db,
            api_key=api_key,
            awb=awb,
            op_type=TmsOperationType.UPDATE_ADDRESS,
            idempotency_key=idempotency_key,
            request_payload=req.model_dump(mode="json"),
            target_fingerprint=_address_fingerprint(line1, landmark, pincode),
            conversation_id=conversation_id,
            call_fn=lambda: self._adapter.update_address(api_key, req, idempotency_key),
        )

    def create_payment_link(
        self,
        db: Session,
        api_key: str,
        awb: str,
        amount_inr: int,
        idempotency_key: str,
        conversation_id: uuid.UUID | None = None,
    ) -> OperationExecutionResult:
        req = PaymentLinkRequest(awb=awb, amount_inr=amount_inr)
        return self._execute_operation(
            db=db,
            api_key=api_key,
            awb=awb,
            op_type=TmsOperationType.CREATE_PAYMENT_LINK,
            idempotency_key=idempotency_key,
            request_payload=req.model_dump(mode="json"),
            target_fingerprint="",
            conversation_id=conversation_id,
            call_fn=lambda: self._adapter.create_payment_link(api_key, req, idempotency_key),
        )

    def mark_rto(
        self,
        db: Session,
        api_key: str,
        awb: str,
        reason: str,
        idempotency_key: str,
        conversation_id: uuid.UUID | None = None,
    ) -> OperationExecutionResult:
        req = RTORequest(awb=awb, reason=reason)
        return self._execute_operation(
            db=db,
            api_key=api_key,
            awb=awb,
            op_type=TmsOperationType.MARK_RTO,
            idempotency_key=idempotency_key,
            request_payload=req.model_dump(mode="json"),
            target_fingerprint="",
            conversation_id=conversation_id,
            call_fn=lambda: self._adapter.mark_rto(api_key, req, idempotency_key),
        )

    def opt_out(
        self,
        db: Session,
        api_key: str,
        awb: str,
        idempotency_key: str,
        reason: str = "CUSTOMER_STOP",
        conversation_id: uuid.UUID | None = None,
    ) -> OperationExecutionResult:
        req = OptOutRequest(awb=awb, reason=reason)
        return self._execute_operation(
            db=db,
            api_key=api_key,
            awb=awb,
            op_type=TmsOperationType.OPT_OUT,
            idempotency_key=idempotency_key,
            request_payload=req.model_dump(mode="json"),
            target_fingerprint="",
            conversation_id=conversation_id,
            call_fn=lambda: self._adapter.opt_out(api_key, req, idempotency_key),
        )

    def _validate_business_eligibility(
        self, shipment: Shipment, op_type: TmsOperationType
    ) -> None:
        if shipment.opted_out and op_type != TmsOperationType.OPT_OUT:
            raise TMSValidationError(f"Shipment {shipment.awb} has opted out of outreach")
        if shipment.current_status == ShipmentStatus.DELIVERED_RESCUED:
            raise TMSDuplicateOperationError(f"Shipment {shipment.awb} is already delivered")
        if op_type == TmsOperationType.SCHEDULE_REATTEMPT:
            if shipment.current_status in (
                ShipmentStatus.REATTEMPT_SCHEDULED,
                ShipmentStatus.RTO_CONFIRMED,
            ):
                raise TMSDuplicateOperationError(
                    f"Duplicate {op_type.value} prevented for shipment {shipment.awb}"
                )
        elif op_type == TmsOperationType.MARK_RTO:
            if shipment.current_status == ShipmentStatus.RTO_CONFIRMED:
                raise TMSDuplicateOperationError(f"RTO already confirmed for {shipment.awb}")
        elif op_type == TmsOperationType.CREATE_PAYMENT_LINK:
            if shipment.payment_link_url:
                raise TMSDuplicateOperationError(
                    f"Payment link already issued for {shipment.awb}"
                )

    def _execute_operation(
        self,
        db: Session,
        api_key: str,
        awb: str,
        op_type: TmsOperationType,
        idempotency_key: str,
        request_payload: dict[str, Any],
        target_fingerprint: str,
        conversation_id: uuid.UUID | None,
        call_fn: Callable[[], TMSOperationResult],
    ) -> OperationExecutionResult:
        # Row-level lock on shipment serializes concurrent writes on the same AWB
        shipment = db.scalar(select(Shipment).where(Shipment.awb == awb).with_for_update())
        if shipment is None:
            raise ValueError(f"Shipment {awb} not found in local database")

        existing = db.scalar(
            select(TmsOperation).where(TmsOperation.idempotency_key == idempotency_key)
        )
        if existing is not None:
            if existing.status == TmsOperationStatus.VERIFIED:
                cached = (
                    TMSOperationResult.model_validate(existing.response_payload)
                    if existing.response_payload
                    else None
                )
                return OperationExecutionResult(
                    verified=True,
                    replayed=True,
                    requires_human_review=False,
                    operation=existing,
                    result=cached,
                )
            if existing.status == TmsOperationStatus.AMBIGUOUS:
                return self.reconcile_operation(db, existing, api_key)

        in_flight = db.scalar(
            select(TmsOperation).where(
                TmsOperation.shipment_id == shipment.id,
                TmsOperation.operation_type == op_type,
                TmsOperation.status.in_(
                    [
                        TmsOperationStatus.PENDING,
                        TmsOperationStatus.IN_FLIGHT,
                        TmsOperationStatus.AMBIGUOUS,
                    ]
                ),
                TmsOperation.idempotency_key != idempotency_key,
            )
        )
        if in_flight is not None:
            raise TMSDuplicateOperationError(
                f"In-flight or ambiguous {op_type.value} already active for {awb}"
            )

        self._validate_business_eligibility(shipment, op_type)

        pre_state = _snapshot_local_shipment(shipment)
        if target_fingerprint:
            pre_state["target_address_fingerprint"] = target_fingerprint

        sanitized_payload = sanitize_dict(request_payload)
        if target_fingerprint:
            sanitized_payload["address_fingerprint"] = target_fingerprint

        if existing is None:
            op = TmsOperation(
                idempotency_key=idempotency_key,
                shipment_id=shipment.id,
                awb=awb,
                conversation_id=conversation_id,
                operation_type=op_type,
                request_payload=sanitized_payload,
                pre_state=pre_state,
                status=TmsOperationStatus.IN_FLIGHT,
                attempt_count=1,
            )
            db.add(op)
            try:
                db.flush()
            except IntegrityError as exc:
                db.rollback()
                raced = db.scalar(
                    select(TmsOperation).where(TmsOperation.idempotency_key == idempotency_key)
                )
                if raced is not None:
                    if raced.status == TmsOperationStatus.VERIFIED:
                        cached = (
                            TMSOperationResult.model_validate(raced.response_payload)
                            if raced.response_payload
                            else None
                        )
                        return OperationExecutionResult(
                            verified=True,
                            replayed=True,
                            requires_human_review=False,
                            operation=raced,
                            result=cached,
                        )
                    if raced.status == TmsOperationStatus.AMBIGUOUS:
                        return self.reconcile_operation(db, raced, api_key)
                raise TMSDuplicateOperationError(
                    f"Concurrent {op_type.value} prevented for shipment {awb}"
                ) from exc
        else:
            op = existing
            op.status = TmsOperationStatus.IN_FLIGHT
            op.pre_state = pre_state
            op.attempt_count += 1
            db.flush()

        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=awb,
                conversation_id=conversation_id,
                event_type="TMS_OP_STARTED",
                actor=TimelineActor.SYSTEM,
                summary=f"Started {op_type.value} (attempt {op.attempt_count})",
                metadata_json={"operation_id": str(op.id), "operation_type": op_type.value},
            )
        )
        db.commit()

        try:
            tms_res: TMSOperationResult = self._call_with_retry(api_key, call_fn)
        except TMSAmbiguousWriteError as exc:
            op.status = TmsOperationStatus.AMBIGUOUS
            op.last_error = sanitize_exception_message(exc)
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=shipment.id,
                    awb=awb,
                    conversation_id=conversation_id,
                    event_type="TMS_OP_AMBIGUOUS",
                    actor=TimelineActor.SYSTEM,
                    summary=f"Write response lost for {op_type.value}; reconciling shipment state",
                    metadata_json={"operation_id": str(op.id)},
                )
            )
            db.commit()
            return self.reconcile_operation(db, op, api_key)
        except TMSError as exc:
            op.status = TmsOperationStatus.FAILED
            op.last_error = sanitize_exception_message(exc)
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=shipment.id,
                    awb=awb,
                    conversation_id=conversation_id,
                    event_type="TMS_OP_FAILED",
                    actor=TimelineActor.SYSTEM,
                    summary=f"{op_type.value} failed: {type(exc).__name__}",
                    metadata_json={"operation_id": str(op.id)},
                )
            )
            db.commit()
            raise

        self._mark_verified(db, shipment, op, tms_res, request_payload, reconciled=False)
        return OperationExecutionResult(
            verified=True,
            replayed=tms_res.status == "REPLAYED",
            requires_human_review=False,
            operation=op,
            result=tms_res,
        )

    def reconcile_operation(
        self,
        db: Session,
        op: TmsOperation,
        api_key: str,
        actor: TimelineActor = TimelineActor.SYSTEM,
    ) -> OperationExecutionResult:
        """Reconcile an AMBIGUOUS write conservatively without creating duplicate keys.

        1. If the adapter explicitly supports `lookup_operation(api_key, idempotency_key)`,
           an exact match confirms this operation applied.
        2. Otherwise, compare authoritative `get_shipment(awb)` state against `op.pre_state`:
           matching target state only verifies the write if a genuine transition occurred
           from `pre_state`. Stale matching or unchanged states remain AMBIGUOUS.
        """
        shipment = db.get(Shipment, op.shipment_id)
        if shipment is None:
            raise ValueError(f"Shipment {op.awb} missing for reconciliation")

        remote: ShipmentDTO = self._call_with_retry(
            api_key, lambda: self._adapter.get_shipment(api_key, op.awb)
        )

        lookup_res: TMSOperationResult | None = None
        lookup_fn = getattr(self._adapter, "lookup_operation", None)
        if callable(lookup_fn):
            lookup_res = self._call_with_retry(
                api_key, lambda: lookup_fn(api_key, op.idempotency_key)
            )

        proven_by_lookup = (
            lookup_res is not None and lookup_res.idempotency_key == op.idempotency_key
        )
        proven_by_transition = self._shipment_transitioned_to_target(remote, op)

        if proven_by_lookup or proven_by_transition:
            reconciled_res = lookup_res or self._synthesized_result_from_shipment(remote, op)
            reconciled_raw = {
                "line1": remote.address.line1,
                "landmark": remote.address.landmark,
                "pincode": remote.address.pincode,
            }
            self._mark_verified(
                db, shipment, op, reconciled_res, reconciled_raw, reconciled=True, actor=actor
            )
            return OperationExecutionResult(
                verified=True,
                replayed=True,
                requires_human_review=False,
                operation=op,
                result=reconciled_res,
            )

        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=op.awb,
                conversation_id=op.conversation_id,
                event_type="TMS_OP_RECONCILIATION_INCONCLUSIVE",
                actor=actor,
                operation_ref=op.tms_operation_ref,
                summary=f"{op.operation_type.value} remains AMBIGUOUS; requires verification",
                metadata_json={"operation_id": str(op.id)},
            )
        )
        db.commit()
        return OperationExecutionResult(
            verified=False,
            replayed=False,
            requires_human_review=True,
            operation=op,
            result=None,
            error="Write outcome inconclusive on TMS; kept AMBIGUOUS for safe review",
        )

    def _shipment_transitioned_to_target(self, remote: ShipmentDTO, op: TmsOperation) -> bool:
        pre = op.pre_state or {}
        after = _snapshot_remote_shipment(remote)

        if op.operation_type == TmsOperationType.SCHEDULE_REATTEMPT:
            req_date = str(op.request_payload.get("scheduled_date"))
            req_slot = op.request_payload.get("slot")
            matches_target = (
                after["status"] == "REATTEMPT_SCHEDULED"
                and after["reattempt_date"] == req_date
                and after["reattempt_slot"] == req_slot
            )
            if not matches_target:
                return False
            was_already_same = (
                pre.get("status") == "REATTEMPT_SCHEDULED"
                and pre.get("reattempt_date") == req_date
                and pre.get("reattempt_slot") == req_slot
            )
            return not was_already_same

        if op.operation_type == TmsOperationType.UPDATE_ADDRESS:
            req_pin = op.request_payload.get("pincode")
            target_fp = op.pre_state.get("target_address_fingerprint") or op.request_payload.get(
                "address_fingerprint"
            )
            matches_target = (
                after["status"] in {"ADDRESS_UPDATED", "NDR"}
                and after["address_pincode"] == req_pin
            )
            if target_fp:
                matches_target = matches_target and after["address_fingerprint"] == target_fp
            if not matches_target:
                return False
            was_already_same = (
                pre.get("status") in {"ADDRESS_UPDATED", "NDR"}
                and pre.get("address_fingerprint") == after["address_fingerprint"]
            )
            return not was_already_same

        if op.operation_type == TmsOperationType.CREATE_PAYMENT_LINK:
            return (
                after["status"] in {"PREPAID_LINK_SENT", "NDR"}
                and bool(after["payment_link_url"])
                and not pre.get("payment_link_url")
            )

        if op.operation_type == TmsOperationType.MARK_RTO:
            return after["status"] == "RTO_CONFIRMED" and pre.get("status") != "RTO_CONFIRMED"

        if op.operation_type == TmsOperationType.OPT_OUT:
            return (
                after["opted_out"] is True
                and after["status"] in {"OPTED_OUT", "NDR"}
                and pre.get("opted_out") is not True
            )

        return False

    def _synthesized_result_from_shipment(
        self, remote: ShipmentDTO, op: TmsOperation
    ) -> TMSOperationResult:
        return TMSOperationResult(
            operation_ref=op.tms_operation_ref or f"RECONCILED-{op.id.hex[:8].upper()}",
            idempotency_key=op.idempotency_key,
            awb=op.awb,
            action=op.operation_type.value.lower(),
            status="REPLAYED",
            reattempt_date=remote.reattempt_date,
            reattempt_slot=remote.reattempt_slot,
            payment_link_url=remote.payment_link_url,
            updated_pincode=remote.address.pincode,
        )

    def _mark_verified(
        self,
        db: Session,
        shipment: Shipment,
        op: TmsOperation,
        tms_res: TMSOperationResult,
        raw_request: dict[str, Any],
        reconciled: bool,
        actor: TimelineActor = TimelineActor.TMS,
    ) -> None:
        now = self._clock.now()
        op.status = TmsOperationStatus.VERIFIED
        op.tms_operation_ref = tms_res.operation_ref
        op.response_payload = sanitize_dict(tms_res.model_dump(mode="json"))
        op.last_error = None
        op.verified_at = now

        if op.operation_type == TmsOperationType.SCHEDULE_REATTEMPT:
            shipment.current_status = ShipmentStatus.REATTEMPT_SCHEDULED
            shipment.reattempt_date = tms_res.reattempt_date
            shipment.reattempt_slot = tms_res.reattempt_slot
        elif op.operation_type == TmsOperationType.UPDATE_ADDRESS:
            shipment.current_status = ShipmentStatus.ADDRESS_UPDATED
            if "line1" in raw_request:
                shipment.address_line1 = raw_request["line1"]
            if "landmark" in raw_request:
                shipment.address_landmark = raw_request["landmark"]
            if "pincode" in raw_request:
                shipment.address_pincode = raw_request["pincode"]
        elif op.operation_type == TmsOperationType.CREATE_PAYMENT_LINK:
            shipment.current_status = ShipmentStatus.PREPAID_LINK_SENT
            shipment.payment_link_url = tms_res.payment_link_url
        elif op.operation_type == TmsOperationType.MARK_RTO:
            shipment.current_status = ShipmentStatus.RTO_CONFIRMED
        elif op.operation_type == TmsOperationType.OPT_OUT:
            shipment.current_status = ShipmentStatus.OPTED_OUT
            shipment.opted_out = True

        event_type = "TMS_OP_RECONCILED" if reconciled else "TMS_OP_VERIFIED"
        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=op.conversation_id,
                event_type=event_type,
                actor=actor if reconciled else TimelineActor.TMS,
                operation_ref=tms_res.operation_ref,
                summary=f"{op.operation_type.value} verified ({tms_res.operation_ref})",
                metadata_json={"operation_id": str(op.id), "operation_ref": tms_res.operation_ref},
            )
        )
        db.commit()

    def confirm_delivery_outcome(
        self, db: Session, awb: str, delivered: bool
    ) -> Shipment:
        """Record final courier delivery confirmation (separate from reattempt scheduling)."""
        shipment = db.scalar(select(Shipment).where(Shipment.awb == awb))
        if shipment is None:
            raise ValueError(f"Shipment {awb} not found")

        now = self._clock.now()
        sim_fn = getattr(self._adapter, "simulate_delivery_outcome", None)
        if callable(sim_fn):
            sim_fn(awb=awb, delivered=delivered, delivered_at=now if delivered else None)

        if delivered:
            shipment.current_status = ShipmentStatus.DELIVERED_RESCUED
            shipment.delivered_at = now
            summary = "Delivery confirmed; shipment counted as rescued"
        else:
            shipment.current_status = ShipmentStatus.RTO_CONFIRMED
            summary = "Reattempt failed; shipment moved to RTO"

        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=awb,
                event_type="DELIVERY_CONFIRMED",
                actor=TimelineActor.TMS,
                summary=summary,
                metadata_json={"delivered": delivered},
            )
        )
        db.commit()
        return shipment
