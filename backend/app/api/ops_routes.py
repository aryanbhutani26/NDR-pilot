import base64
import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from decimal import Decimal
from statistics import median
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import IST
from app.core.config import get_settings
from app.core.database import get_db
from app.core.dependencies import RuntimeContainer, get_runtime_container
from app.models.entities import (
    Conversation,
    Message,
    NdrEvent,
    OutreachJob,
    PollingCheckpoint,
    Shipment,
    ShipmentTimelineEvent,
    TmsOperation,
)
from app.models.enums import (
    ConversationState,
    MessageSender,
    OutreachJobStatus,
    ShipmentStatus,
    TmsOperationStatus,
)
from app.schemas.api import (
    ConversationDetailResponse,
    ConversationSummaryDTO,
    DeliveryOutcomeRequest,
    MessageDTO,
    OperatorActionRequest,
    OperatorReplyRequest,
    OpsMetricsResponse,
    OpsOutreachRunRequest,
    OpsOutreachRunResponse,
    OpsSessionLoginRequest,
    OpsSessionResponse,
    OutreachJobDTO,
    PaginatedConversationsResponse,
    PaginatedShipmentsResponse,
    ReviewerDemoConfigResponse,
    ShipmentDetailResponse,
    ShipmentSummaryDTO,
    TimelineEventDTO,
    TmsOperationDTO,
    WorkerStatusResponse,
)
from app.workers.outreach_worker import OutreachWorker
from app.workers.runner import run_worker_cycle

_bearer = HTTPBearer(auto_error=False)
OPS_SESSION_COOKIE = "ndr_ops_session"
_SESSION_TTL_SECONDS = 86400
OpsRole = Literal["operator", "reviewer"]
_RESTRICTED_REVIEWER_ACTIONS = [
    "POST /api/ops/workers/run-once",
    "POST /api/ops/outreach/run",
]


@dataclass(frozen=True)
class OpsAuthContext:
    operator_id: str
    role: OpsRole


def _sign_session_cookie(
    operator_id: str,
    secret: str,
    ttl_seconds: int = _SESSION_TTL_SECONDS,
    role: OpsRole = "operator",
) -> str:
    payload = {
        "sub": operator_id,
        "role": role,
        "exp": int(time.time()) + ttl_seconds,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_session_cookie(
    raw_cookie: str | None, secret: str
) -> tuple[str, OpsRole] | None:
    if not raw_cookie or "." not in raw_cookie:
        return None
    b64, sig = raw_cookie.rsplit(".", 1)
    expected_sig = hmac.new(
        secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        sub = str(payload.get("sub", "")).strip()
        exp = int(payload.get("exp", 0))
        raw_role = str(payload.get("role", "operator")).strip()
        role: OpsRole = "reviewer" if raw_role == "reviewer" else "operator"
    except Exception:
        return None
    if not sub or exp <= int(time.time()):
        return None
    return sub, role


def _is_https_request(request: Request) -> bool:
    return (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )


def _match_token_role(candidate: str, settings) -> OpsRole | None:
    if hmac.compare_digest(candidate, settings.ops_api_token):
        return "operator"
    reviewer_token = settings.ops_reviewer_token.strip()
    if reviewer_token and hmac.compare_digest(candidate, reviewer_token):
        return "reviewer"
    return None


def _resolve_ops_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> OpsAuthContext:
    settings = get_settings()
    if credentials is not None:
        role = _match_token_role(credentials.credentials, settings)
        if role is not None:
            op_id = (
                settings.reviewer_operator_id
                if role == "reviewer"
                else "ops-token"
            )
            return OpsAuthContext(operator_id=op_id, role=role)
    verified = _verify_session_cookie(
        request.cookies.get(OPS_SESSION_COOKIE), settings.ops_auth_secret
    )
    if verified is not None:
        sub, role = verified
        return OpsAuthContext(operator_id=sub, role=role)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing operations bearer token",
    )


def _require_ops_auth(
    auth: OpsAuthContext = Depends(_resolve_ops_auth),
) -> OpsAuthContext:
    return auth


def _require_full_operator(
    auth: OpsAuthContext = Depends(_resolve_ops_auth),
) -> OpsAuthContext:
    if auth.role != "operator":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Reviewer demo access blocks batch Sync & Outreach triggers to protect "
                "live Gemini/OpenAI LLM quota. Sign in with the full Operations Bearer "
                "Token to run batch jobs."
            ),
        )
    return auth


auth_router = APIRouter(prefix="/api/ops/auth", tags=["operations-auth"])


@auth_router.post(
    "/session",
    response_model=OpsSessionResponse,
    response_model_exclude_none=True,
)
def create_ops_session(
    payload: OpsSessionLoginRequest,
    request: Request,
    response: Response,
) -> OpsSessionResponse:
    """Exchange OPS_API_TOKEN (or optional OPS_REVIEWER_TOKEN) for an HttpOnly session cookie."""
    settings = get_settings()
    clean_operator = payload.operator_id.strip()
    if not clean_operator:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Operator ID is required"
        )
    role = _match_token_role(payload.token.strip(), settings)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid operations bearer token",
        )
    signed = _sign_session_cookie(
        clean_operator, settings.ops_auth_secret, role=role
    )
    response.set_cookie(
        key=OPS_SESSION_COOKIE,
        value=signed,
        max_age=_SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request),
        path="/",
    )
    return OpsSessionResponse(
        authenticated=True,
        operator_id=clean_operator,
        role="reviewer" if role == "reviewer" else None,
    )


@auth_router.get(
    "/session",
    response_model=OpsSessionResponse,
    response_model_exclude_none=True,
)
def get_ops_session(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> OpsSessionResponse:
    """Verify and restore an existing operator session across page refreshes."""
    settings = get_settings()
    verified = _verify_session_cookie(
        request.cookies.get(OPS_SESSION_COOKIE), settings.ops_auth_secret
    )
    if verified is not None:
        operator_id, role = verified
        return OpsSessionResponse(
            authenticated=True,
            operator_id=operator_id,
            role="reviewer" if role == "reviewer" else None,
        )
    if credentials is not None:
        role = _match_token_role(credentials.credentials, settings)
        if role is not None:
            return OpsSessionResponse(
                authenticated=True,
                operator_id=(
                    settings.reviewer_operator_id
                    if role == "reviewer"
                    else "ops-token"
                ),
                role="reviewer" if role == "reviewer" else None,
            )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="No active operator session",
    )


@auth_router.get("/demo", response_model=ReviewerDemoConfigResponse)
def get_reviewer_demo_config() -> ReviewerDemoConfigResponse:
    """Public capability metadata for optional 1-click Hackathon Reviewer sign-in."""
    settings = get_settings()
    return ReviewerDemoConfigResponse(
        enabled=settings.enable_reviewer_demo,
        operator_id=settings.reviewer_operator_id,
        passcode_configured=bool(settings.ops_reviewer_token.strip()),
        restricted_actions=list(_RESTRICTED_REVIEWER_ACTIONS),
    )


@auth_router.post(
    "/demo",
    response_model=OpsSessionResponse,
    response_model_exclude_none=True,
)
def create_reviewer_demo_session(
    request: Request,
    response: Response,
) -> OpsSessionResponse:
    """Start a scoped Reviewer Demo session cookie when ENABLE_REVIEWER_DEMO=true."""
    settings = get_settings()
    if not settings.enable_reviewer_demo:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reviewer demo login is disabled",
        )
    operator_id = settings.reviewer_operator_id.strip() or "reviewer.ops"
    signed = _sign_session_cookie(
        operator_id, settings.ops_auth_secret, role="reviewer"
    )
    response.set_cookie(
        key=OPS_SESSION_COOKIE,
        value=signed,
        max_age=_SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request),
        path="/",
    )
    return OpsSessionResponse(
        authenticated=True,
        operator_id=operator_id,
        role="reviewer",
    )


@auth_router.delete("/session", response_model=OpsSessionResponse)
def delete_ops_session(request: Request, response: Response) -> OpsSessionResponse:
    """Clear the HttpOnly operator session cookie."""
    response.delete_cookie(
        key=OPS_SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request),
    )
    return OpsSessionResponse(authenticated=False, operator_id=None)


router = APIRouter(
    prefix="/api/ops",
    tags=["operations"],
    dependencies=[Depends(_require_ops_auth)],
)


def _to_shipment_summary(
    ship: Shipment,
    latest_ndr: NdrEvent | None = None,
) -> ShipmentSummaryDTO:
    return ShipmentSummaryDTO(
        awb=ship.awb,
        brand=ship.brand,
        payment_mode=ship.payment_mode,
        cod_amount=ship.cod_amount,
        customer_phone_masked=ship.customer_phone_masked,
        preferred_language=ship.preferred_language,
        address_city=ship.address_city,
        address_pincode=ship.address_pincode,
        current_status=ship.current_status.value,
        opted_out=ship.opted_out,
        reattempt_date=ship.reattempt_date,
        reattempt_slot=ship.reattempt_slot,
        delivered_at=ship.delivered_at,
        latest_reason_code=latest_ndr.reason_code.value if latest_ndr else None,
        latest_attempted_at=latest_ndr.attempted_at if latest_ndr else None,
        sla_breached=latest_ndr.sla_breached if latest_ndr else None,
    )


def _to_conv_summary(
    conv: Conversation,
    ship: Shipment | None = None,
    ndr: NdrEvent | None = None,
) -> ConversationSummaryDTO:
    return ConversationSummaryDTO(
        id=conv.id,
        awb=conv.awb,
        brand=ship.brand if ship else None,
        reason_code=ndr.reason_code.value if ndr else None,
        state=conv.state.value,
        detected_language=conv.detected_language,
        active_intent=conv.active_intent,
        reminder_count=conv.reminder_count,
        human_takeover=conv.human_takeover,
        assigned_operator=conv.assigned_operator,
        cost_inr=conv.cost_inr,
        cost_source=conv.cost_source,
        updated_at=conv.updated_at,
    )


def _to_operation_dto(op: TmsOperation) -> TmsOperationDTO:
    return TmsOperationDTO(
        id=op.id,
        idempotency_key=op.idempotency_key,
        awb=op.awb,
        operation_type=op.operation_type.value,
        status=op.status.value,
        attempt_count=op.attempt_count,
        tms_operation_ref=op.tms_operation_ref,
        last_error=op.last_error,
        verified_at=op.verified_at,
        created_at=op.created_at,
    )


def _to_timeline_dto(ev: ShipmentTimelineEvent) -> TimelineEventDTO:
    return TimelineEventDTO(
        id=ev.id,
        awb=ev.awb,
        conversation_id=ev.conversation_id,
        event_type=ev.event_type,
        actor=ev.actor.value,
        operation_ref=ev.operation_ref,
        summary=ev.summary,
        metadata=ev.metadata_json,
        created_at=ev.created_at,
    )


@router.get("/metrics", response_model=OpsMetricsResponse)
def get_ops_metrics(
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
) -> OpsMetricsResponse:
    total_ndr = db.scalar(select(func.count(NdrEvent.id))) or 0
    total_ships = db.scalar(select(func.count(Shipment.id))) or 0
    contacted_ndr = (
        db.scalar(select(func.count(NdrEvent.id)).where(NdrEvent.first_contacted_at.is_not(None)))
        or 0
    )
    sla_ok = (
        db.scalar(
            select(func.count(NdrEvent.id)).where(
                NdrEvent.first_contacted_at.is_not(None),
                NdrEvent.sla_breached.is_(False),
            )
        )
        or 0
    )

    convs = db.scalars(select(Conversation)).all()
    responded_count = sum(1 for c in convs if c.last_customer_message_at is not None)
    resolved_count = sum(1 for c in convs if c.state == ConversationState.RESOLVED)
    human_review_count = sum(1 for c in convs if c.state == ConversationState.HUMAN_REVIEW)

    ships = db.scalars(select(Shipment)).all()
    reattempt_scheduled_count = sum(
        1 for s in ships if s.current_status == ShipmentStatus.REATTEMPT_SCHEDULED
    )
    rescued_delivered_count = sum(
        1 for s in ships if s.current_status == ShipmentStatus.DELIVERED_RESCUED
    )
    rto_count = sum(1 for s in ships if s.current_status == ShipmentStatus.RTO_CONFIRMED)
    opted_out_count = sum(1 for s in ships if s.opted_out)

    resolution_minutes = [
        (c.resolved_at - c.created_at).total_seconds() / 60.0
        for c in convs
        if c.resolved_at is not None
    ]
    med_res = round(median(resolution_minutes), 2) if resolution_minutes else None

    _in_rate = Decimal("0.0150")
    _out_rate = Decimal("0.0600")
    _msg_rate = Decimal("0.1500")

    verified_msg_counts = dict(
        db.execute(
            select(Message.conversation_id, func.count(Message.id))
            .where(
                Message.sender == MessageSender.AGENT,
                Message.delivery_status.in_(["ACCEPTED", "DELIVERED"]),
            )
            .group_by(Message.conversation_id)
        ).all()
    )
    db_only_msg_total = (
        db.scalar(
            select(func.count(Message.id)).where(
                Message.sender == MessageSender.AGENT,
                Message.delivery_status == "DB_ONLY",
            )
        )
        or 0
    )

    llm_cost_total = Decimal("0.0000")
    verified_msg_cost_total = Decimal("0.0000")
    simulated_db_only_cost = (_msg_rate * Decimal(db_only_msg_total)).quantize(Decimal("0.0001"))

    cost_by_source: dict[str, Decimal] = {}
    lang_breakdown: dict[str, int] = {}
    for c in convs:
        c_llm = (
            (Decimal(c.llm_input_tokens) / Decimal(1000)) * _in_rate
            + (Decimal(c.llm_output_tokens) / Decimal(1000)) * _out_rate
        ).quantize(Decimal("0.0001"))
        c_verified_msg = (_msg_rate * Decimal(verified_msg_counts.get(c.id, 0))).quantize(
            Decimal("0.0001")
        )
        llm_cost_total += c_llm
        verified_msg_cost_total += c_verified_msg
        c_actual = c_llm + c_verified_msg
        if c_actual > Decimal("0.0000"):
            cost_by_source[c.cost_source] = (
                cost_by_source.get(c.cost_source, Decimal("0.0000")) + c_actual
            )
        lang_key = c.detected_language or "unknown"
        lang_breakdown[lang_key] = lang_breakdown.get(lang_key, 0) + 1

    total_cost = (
        llm_cost_total
        + verified_msg_cost_total
        + (
            simulated_db_only_cost
            if container.settings.bill_db_only_messaging
            else Decimal("0.0000")
        )
    ).quantize(Decimal("0.0001"))

    reason_rows = db.execute(
        select(NdrEvent.reason_code, func.count(NdrEvent.id)).group_by(NdrEvent.reason_code)
    ).all()
    reason_breakdown = {r.value: cnt for r, cnt in reason_rows}

    cost_per_rescued = (
        (total_cost / Decimal(rescued_delivered_count)).quantize(Decimal("0.0001"))
        if rescued_delivered_count > 0
        else None
    )
    threshold = Decimal(str(container.settings.cost_alert_threshold_inr))
    threshold_exceeded = cost_per_rescued is not None and cost_per_rescued > threshold

    ambiguous_cnt = (
        db.scalar(
            select(func.count(TmsOperation.id)).where(
                TmsOperation.status == TmsOperationStatus.AMBIGUOUS
            )
        )
        or 0
    )
    failed_cnt = (
        db.scalar(
            select(func.count(TmsOperation.id)).where(
                TmsOperation.status == TmsOperationStatus.FAILED
            )
        )
        or 0
    )

    attempted_reattempts = reattempt_scheduled_count + rescued_delivered_count

    dry_scan = container.outreach_dispatcher.scan_and_enqueue(db, dry_run=True)
    outreach_queued = (
        db.scalar(
            select(func.count(OutreachJob.id)).where(
                OutreachJob.status.in_(
                    [
                        OutreachJobStatus.PENDING,
                        OutreachJobStatus.IN_FLIGHT,
                        OutreachJobStatus.AMBIGUOUS,
                    ]
                )
            )
        )
        or 0
    )
    outreach_attempted = (
        db.scalar(
            select(func.count(OutreachJob.id)).where(OutreachJob.attempt_count >= 1)
        )
        or 0
    )
    whatsapp_accepted = (
        db.scalar(
            select(func.count(OutreachJob.id)).where(
                OutreachJob.status.in_(
                    [OutreachJobStatus.PROVIDER_ACCEPTED, OutreachJobStatus.DELIVERED]
                )
            )
        )
        or 0
    )
    whatsapp_delivered = (
        db.scalar(
            select(func.count(OutreachJob.id)).where(
                OutreachJob.status == OutreachJobStatus.DELIVERED
            )
        )
        or 0
    )
    outreach_db_only = (
        db.scalar(
            select(func.count(OutreachJob.id)).where(
                OutreachJob.status == OutreachJobStatus.DISPATCHED_DB_ONLY
            )
        )
        or 0
    )
    legacy_db_only = (
        db.scalar(
            select(func.count(func.distinct(Message.conversation_id)))
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Conversation.is_eval.is_(False),
                Message.sender == MessageSender.AGENT,
                Message.delivery_status == "DB_ONLY",
                ~Conversation.id.in_(
                    select(OutreachJob.conversation_id).where(
                        OutreachJob.conversation_id.is_not(None)
                    )
                ),
            )
        )
        or 0
    )

    return OpsMetricsResponse(
        total_ndr_events=total_ndr,
        total_shipments=total_ships,
        contacted_count=contacted_ndr,
        responded_count=responded_count,
        resolved_count=resolved_count,
        reattempt_scheduled_count=reattempt_scheduled_count,
        rescued_delivered_count=rescued_delivered_count,
        rto_count=rto_count,
        opted_out_count=opted_out_count,
        human_review_count=human_review_count,
        ndrs_ingested_count=total_ndr,
        eligible_for_outreach_count=dry_scan.eligible_candidates,
        outreach_queued_count=outreach_queued,
        outreach_attempted_count=outreach_attempted,
        whatsapp_accepted_count=whatsapp_accepted,
        whatsapp_delivered_count=whatsapp_delivered,
        db_only_outreach_count=outreach_db_only + legacy_db_only,
        contact_rate=round(contacted_ndr / total_ndr, 4) if total_ndr else 0.0,
        response_rate=round(responded_count / len(convs), 4) if convs else 0.0,
        resolution_rate=round(resolved_count / len(convs), 4) if convs else 0.0,
        rto_rate=round(rto_count / total_ships, 4) if total_ships else 0.0,
        reattempt_delivery_success_rate=(
            round(rescued_delivered_count / attempted_reattempts, 4)
            if attempted_reattempts
            else 0.0
        ),
        sla_within_30m_rate=round(sla_ok / contacted_ndr, 4) if contacted_ndr else 0.0,
        median_resolution_minutes=med_res,
        total_cost_inr=total_cost,
        llm_cost_inr=llm_cost_total,
        verified_messaging_cost_inr=verified_msg_cost_total,
        simulated_db_only_cost_inr=simulated_db_only_cost,
        cost_per_rescued_inr=cost_per_rescued,
        cost_alert_threshold_inr=threshold,
        cost_threshold_exceeded=threshold_exceeded,
        cost_by_source=cost_by_source,
        language_breakdown=lang_breakdown,
        reason_breakdown=reason_breakdown,
        ambiguous_operations_count=ambiguous_cnt,
        failed_operations_count=failed_cnt,
    )


@router.get("/shipments", response_model=PaginatedShipmentsResponse)
def list_shipments(
    awb: str | None = None,
    reason_code: str | None = None,
    language: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    brand: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
) -> PaginatedShipmentsResponse:
    stmt = select(Shipment)
    if awb:
        stmt = stmt.where(Shipment.awb.ilike(f"%{awb.strip()}%"))
    if brand:
        stmt = stmt.where(Shipment.brand == brand)
    if language:
        stmt = stmt.where(Shipment.preferred_language == language)
    if status_filter:
        stmt = stmt.where(Shipment.current_status == status_filter)
    if reason_code or date_from or date_to:
        stmt = stmt.join(NdrEvent, NdrEvent.shipment_id == Shipment.id)
        if reason_code:
            stmt = stmt.where(NdrEvent.reason_code == reason_code)
        if date_from:
            stmt = stmt.where(
                NdrEvent.attempted_at >= datetime.combine(date_from, dt_time.min, tzinfo=IST)
            )
        if date_to:
            stmt = stmt.where(
                NdrEvent.attempted_at <= datetime.combine(date_to, dt_time.max, tzinfo=IST)
            )
        stmt = stmt.distinct()

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(
        stmt.order_by(Shipment.updated_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()

    items: list[ShipmentSummaryDTO] = []
    for ship in rows:
        latest_ndr = db.scalar(
            select(NdrEvent)
            .where(NdrEvent.shipment_id == ship.id)
            .order_by(NdrEvent.attempted_at.desc())
        )
        items.append(_to_shipment_summary(ship, latest_ndr))

    return PaginatedShipmentsResponse(
        items=items,
        page=page,
        page_size=page_size,
        total=total,
        has_next=(page * page_size) < total,
    )


@router.get("/shipments/{awb}", response_model=ShipmentDetailResponse)
def get_shipment_detail(awb: str, db: Session = Depends(get_db)) -> ShipmentDetailResponse:
    ship = db.scalar(select(Shipment).where(Shipment.awb == awb))
    if ship is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shipment not found")

    latest_ndr = db.scalar(
        select(NdrEvent)
        .where(NdrEvent.shipment_id == ship.id)
        .order_by(NdrEvent.attempted_at.desc())
    )
    ops = db.scalars(
        select(TmsOperation)
        .where(TmsOperation.shipment_id == ship.id)
        .order_by(TmsOperation.created_at.desc())
    ).all()
    timeline = db.scalars(
        select(ShipmentTimelineEvent)
        .where(ShipmentTimelineEvent.shipment_id == ship.id)
        .order_by(ShipmentTimelineEvent.created_at.asc())
    ).all()
    convs = db.scalars(
        select(Conversation)
        .where(Conversation.shipment_id == ship.id)
        .order_by(Conversation.created_at.desc())
    ).all()

    return ShipmentDetailResponse(
        shipment=_to_shipment_summary(ship, latest_ndr),
        operations=[_to_operation_dto(o) for o in ops],
        timeline=[_to_timeline_dto(t) for t in timeline],
        conversations=[_to_conv_summary(c, ship, latest_ndr) for c in convs],
    )


@router.post("/shipments/{awb}/delivery-outcome", response_model=ShipmentSummaryDTO)
def record_delivery_outcome(
    awb: str,
    payload: DeliveryOutcomeRequest,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
) -> ShipmentSummaryDTO:
    try:
        ship = container.tms_service.confirm_delivery_outcome(db, awb, delivered=payload.delivered)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    latest_ndr = db.scalar(
        select(NdrEvent)
        .where(NdrEvent.shipment_id == ship.id)
        .order_by(NdrEvent.attempted_at.desc())
    )
    return _to_shipment_summary(ship, latest_ndr)


@router.get("/conversations", response_model=PaginatedConversationsResponse)
def list_conversations(
    state: str | None = None,
    language: str | None = None,
    human_takeover: bool | None = None,
    awb: str | None = None,
    brand: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
) -> PaginatedConversationsResponse:
    stmt = (
        select(Conversation)
        .join(Shipment, Shipment.id == Conversation.shipment_id)
        .join(NdrEvent, NdrEvent.id == Conversation.ndr_event_id)
    )
    if state:
        stmt = stmt.where(Conversation.state == state)
    if language:
        stmt = stmt.where(Conversation.detected_language == language)
    if human_takeover is not None:
        stmt = stmt.where(Conversation.human_takeover == human_takeover)
    if awb:
        stmt = stmt.where(Conversation.awb.ilike(f"%{awb.strip()}%"))
    if brand:
        stmt = stmt.where(Shipment.brand == brand)

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(
        stmt.order_by(Conversation.updated_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    items: list[ConversationSummaryDTO] = []
    for conv in rows:
        ship = db.get(Shipment, conv.shipment_id)
        ndr = db.get(NdrEvent, conv.ndr_event_id)
        items.append(_to_conv_summary(conv, ship, ndr))

    return PaginatedConversationsResponse(
        items=items,
        page=page,
        page_size=page_size,
        total=total,
        has_next=(page * page_size) < total,
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailResponse)
def get_conversation_detail(
    conversation_id: uuid.UUID, db: Session = Depends(get_db)
) -> ConversationDetailResponse:
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    ship = db.get(Shipment, conv.shipment_id)
    ndr = db.get(NdrEvent, conv.ndr_event_id)
    assert ship is not None

    msgs = db.scalars(
        select(Message)
        .where(Message.conversation_id == conv.id)
        .order_by(Message.created_at.asc())
    ).all()
    ops = db.scalars(
        select(TmsOperation)
        .where(TmsOperation.shipment_id == ship.id)
        .order_by(TmsOperation.created_at.desc())
    ).all()
    timeline = db.scalars(
        select(ShipmentTimelineEvent)
        .where(ShipmentTimelineEvent.shipment_id == ship.id)
        .order_by(ShipmentTimelineEvent.created_at.asc())
    ).all()

    return ConversationDetailResponse(
        conversation=_to_conv_summary(conv, ship, ndr),
        shipment=_to_shipment_summary(ship, ndr),
        messages=[
            MessageDTO(
                id=m.id,
                sender=m.sender.value,
                content=m.content,
                language=m.language,
                created_at=m.created_at,
            )
            for m in msgs
        ],
        operations=[_to_operation_dto(o) for o in ops],
        timeline=[_to_timeline_dto(t) for t in timeline],
    )


@router.post("/conversations/{conversation_id}/takeover", response_model=ConversationSummaryDTO)
def takeover_conversation(
    conversation_id: uuid.UUID,
    payload: OperatorActionRequest,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
) -> ConversationSummaryDTO:
    try:
        conv = container.conversation_service.takeover_conversation(
            db, conversation_id, payload.operator_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _to_conv_summary(
        conv, db.get(Shipment, conv.shipment_id), db.get(NdrEvent, conv.ndr_event_id)
    )


@router.post("/conversations/{conversation_id}/release", response_model=ConversationSummaryDTO)
def release_conversation(
    conversation_id: uuid.UUID,
    payload: OperatorActionRequest,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
) -> ConversationSummaryDTO:
    try:
        conv = container.conversation_service.release_conversation(
            db, conversation_id, payload.operator_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _to_conv_summary(
        conv, db.get(Shipment, conv.shipment_id), db.get(NdrEvent, conv.ndr_event_id)
    )


@router.post("/conversations/{conversation_id}/reply", response_model=MessageDTO)
def operator_reply(
    conversation_id: uuid.UUID,
    payload: OperatorReplyRequest,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
) -> MessageDTO:
    try:
        msg = container.conversation_service.add_operator_message(
            db, conversation_id, payload.operator_id, payload.text
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return MessageDTO(
        id=msg.id,
        sender=msg.sender.value,
        content=msg.content,
        language=msg.language,
        created_at=msg.created_at,
    )


@router.get("/operations", response_model=list[TmsOperationDTO])
def list_tms_operations(
    status_filter: str | None = Query(default=None, alias="status"),
    awb: str | None = None,
    operation_type: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[TmsOperationDTO]:
    stmt = select(TmsOperation)
    if status_filter:
        stmt = stmt.where(TmsOperation.status == status_filter)
    if awb:
        stmt = stmt.where(TmsOperation.awb == awb)
    if operation_type:
        stmt = stmt.where(TmsOperation.operation_type == operation_type)
    rows = db.scalars(stmt.order_by(TmsOperation.updated_at.desc()).limit(limit)).all()
    return [_to_operation_dto(op) for op in rows]


@router.get("/workers/status", response_model=WorkerStatusResponse)
def get_workers_status(
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
) -> WorkerStatusResponse:
    cp = db.scalar(select(PollingCheckpoint).where(PollingCheckpoint.job_name == "ndr_poller"))
    ambiguous_cnt = (
        db.scalar(
            select(func.count(TmsOperation.id)).where(
                TmsOperation.status == TmsOperationStatus.AMBIGUOUS
            )
        )
        or 0
    )
    failed_cnt = (
        db.scalar(
            select(func.count(TmsOperation.id)).where(
                TmsOperation.status == TmsOperationStatus.FAILED
            )
        )
        or 0
    )
    cutoff = container.clock.now() - timedelta(minutes=15)
    reminder_stmt = (
        select(func.count(Conversation.id))
        .join(Shipment, Shipment.id == Conversation.shipment_id)
        .where(
            Conversation.human_takeover.is_(False),
            Shipment.opted_out.is_(False),
            Conversation.reminder_count == 0,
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
    )
    if (
        container.settings.messaging_mode == "db_only"
        and container.settings.reminder_skip_db_only
    ):
        verified_conv_ids = select(Message.conversation_id).where(
            Message.sender == MessageSender.AGENT,
            Message.delivery_status.in_(["ACCEPTED", "DELIVERED"]),
        )
        reminder_stmt = reminder_stmt.where(Conversation.id.in_(verified_conv_ids))
    eligible_reminders = db.scalar(reminder_stmt) or 0
    return WorkerStatusResponse(
        poller_status=cp.status if cp else "NOT_INITIALIZED",
        last_completed_page=cp.last_completed_page if cp else 0,
        last_ndr_id=cp.last_ndr_id if cp else None,
        total_events_ingested=cp.total_events_ingested if cp else 0,
        last_run_completed_at=cp.last_run_completed_at if cp else None,
        last_error=cp.last_error if cp else None,
        ambiguous_operations_count=ambiguous_cnt,
        failed_operations_count=failed_cnt,
        eligible_reminders_count=eligible_reminders,
    )


@router.post("/outreach/run", response_model=OpsOutreachRunResponse)
def run_controlled_outreach(
    payload: OpsOutreachRunRequest,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
    _auth: OpsAuthContext = Depends(_require_full_operator),
) -> OpsOutreachRunResponse:
    """Guarded operations endpoint to scan/dry-run or dispatch eligible uncontacted NDRs."""
    if not payload.eligible_only:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only eligible uncontacted records may be included in outreach runs",
        )

    worker = OutreachWorker(dispatcher=container.outreach_dispatcher, clock=container.clock)
    out = worker.run_once(
        db,
        batch_size=payload.batch_size,
        brand=payload.brand,
        dry_run=payload.dry_run,
        api_key=container.settings.tms_api_key,
    )
    return OpsOutreachRunResponse(
        dry_run=payload.dry_run,
        candidates_found=out.scan.candidates_found,
        eligible_candidates=out.scan.eligible_candidates,
        ineligible_candidates=out.scan.ineligible_candidates,
        skipped_by_reason=out.scan.skipped_by_reason,
        jobs_created=out.scan.jobs_created,
        already_contacted=out.scan.already_contacted,
        already_queued=out.scan.already_queued,
        stale_superseded_events=out.scan.stale_superseded_events,
        potential_duplicate_customer_contacts=out.scan.potential_duplicate_customer_contacts,
        dispatched_count=out.dispatch.dispatched_count,
        db_only_count=out.dispatch.db_only_count,
        provider_accepted_count=out.dispatch.provider_accepted_count,
        delivered_count=out.dispatch.delivered_count,
        ambiguous_count=out.dispatch.ambiguous_count,
        provider_failures=out.dispatch.provider_failures,
    )


@router.get("/outreach/jobs", response_model=list[OutreachJobDTO])
def list_outreach_jobs(
    status_filter: str | None = Query(default=None, alias="status"),
    brand: str | None = None,
    awb: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[OutreachJobDTO]:
    stmt = select(OutreachJob)
    if status_filter:
        stmt = stmt.where(OutreachJob.status == status_filter)
    if brand:
        stmt = stmt.where(OutreachJob.brand == brand)
    if awb:
        stmt = stmt.where(OutreachJob.awb == awb)
    rows = db.scalars(stmt.order_by(OutreachJob.created_at.desc()).limit(limit)).all()
    return [
        OutreachJobDTO(
            id=j.id,
            idempotency_key=j.idempotency_key,
            awb=j.awb,
            brand=j.brand,
            status=j.status.value,
            delivery_status=j.delivery_status,
            attempt_count=j.attempt_count,
            provider_name=j.provider_name,
            provider_message_id=j.provider_message_id,
            skip_reason=j.skip_reason,
            last_error=j.last_error,
            accepted_at=j.accepted_at,
            delivered_at=j.delivered_at,
            created_at=j.created_at,
        )
        for j in rows
    ]


@router.post("/workers/run-once")
def run_worker_cycle_ops(
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
    _auth: OpsAuthContext = Depends(_require_full_operator),
) -> dict[str, object]:
    """Trigger one full poll -> outreach -> reminder -> reconciliation cycle on demand."""
    summary = run_worker_cycle(
        db=db,
        container=container,
        max_pages=1,
        max_outreach_batches=1,
        batch_size=min(20, container.settings.outreach_batch_size),
        reminder_batch_limit=15,
    )
    return {"ok": True, **summary}
