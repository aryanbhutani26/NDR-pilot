import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.dependencies import RuntimeContainer, get_runtime_container
from app.core.logging import get_logger
from app.integrations.tms.base import (
    AddressDTO,
    CustomerDTO,
    ItemDTO,
    NDREventDTO,
    TMSError,
    TMSNotFoundError,
)
from app.models.entities import NdrEvent, Shipment
from app.schemas.api import (
    EvalMessageItem,
    EvalSendMessageRequest,
    EvalSendMessageResponse,
    EvalStartConversationRequest,
    EvalStartConversationResponse,
)

logger = get_logger(__name__)


def _require_eval_enabled() -> None:
    if not get_settings().enable_eval_api:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Evaluation API is disabled",
        )


router = APIRouter(
    prefix="/api/eval",
    tags=["evaluation"],
    dependencies=[Depends(_require_eval_enabled)],
)


def _ensure_shipment_ingested_for_eval(
    db: Session,
    container: RuntimeContainer,
    awb: str,
    api_key: str,
) -> None:
    existing_ship = db.scalar(select(Shipment).where(Shipment.awb == awb))
    existing_ndr = (
        db.scalar(select(NdrEvent).where(NdrEvent.shipment_id == existing_ship.id))
        if existing_ship is not None
        else None
    )
    if existing_ship is not None and existing_ndr is not None:
        return

    ndr_dto = container.tms_service.get_latest_ndr_for_awb(api_key, awb)
    if ndr_dto is not None:
        container.tms_service._persist_ndr_event(db, ndr_dto)
        db.commit()
        return

    remote = container.tms_service.get_shipment_from_tms(api_key, awb)
    dto = NDREventDTO(
        ndr_id=remote.latest_ndr_id or f"NDREVAL-{remote.awb}",
        awb=remote.awb,
        brand=remote.brand,
        reason_code=remote.latest_reason_code or "CUSTOMER_NOT_REACHABLE",
        courier_remark="Fetched via eval conversation start",
        attempt_no=1,
        attempted_at=container.clock.now(),
        payment_mode=remote.payment_mode,
        cod_amount=remote.cod_amount,
        customer=CustomerDTO(
            name=remote.customer.name,
            phone=remote.customer.phone,
            preferred_language=remote.customer.preferred_language,
        ),
        address=AddressDTO(
            line1=remote.address.line1,
            city=remote.address.city,
            pincode=remote.address.pincode,
            landmark=remote.address.landmark,
        ),
        items=[ItemDTO(sku=i.sku, name=i.name, qty=i.qty) for i in remote.items],
    )
    container.tms_service._persist_ndr_event(db, dto)
    db.commit()


@router.post("/conversations", response_model=EvalStartConversationResponse)
def start_eval_conversation(
    payload: EvalStartConversationRequest,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
) -> EvalStartConversationResponse:
    try:
        _ensure_shipment_ingested_for_eval(db, container, payload.awb, payload.tms_api_key)
        out = container.conversation_service.start_conversation(
            db=db,
            awb=payload.awb,
            api_key=payload.tms_api_key,
            is_eval=True,
        )
    except TMSNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TMSError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"TMS unavailable: {type(exc).__name__}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    conv_id = str(out.conversation_id)
    container.eval_key_vault.put(conv_id, payload.tms_api_key)
    return EvalStartConversationResponse(
        conversation_id=conv_id,
        messages=[EvalMessageItem(text=msg) for msg in out.messages],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=EvalSendMessageResponse)
def send_eval_message(
    conversation_id: str,
    payload: EvalSendMessageRequest,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
) -> EvalSendMessageResponse:
    try:
        conv_uuid = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid conversation_id"
        ) from exc

    api_key = container.eval_key_vault.get(conversation_id) or container.settings.tms_api_key
    try:
        out = container.conversation_service.handle_customer_message(
            db=db,
            conversation_id=conv_uuid,
            text=payload.text,
            api_key=api_key,
        )
    except TMSError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"TMS write failed: {type(exc).__name__}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return EvalSendMessageResponse(
        messages=[EvalMessageItem(text=msg) for msg in out.messages],
    )
