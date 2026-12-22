"""Vercel Cron worker-cycle endpoint and verified TMS inbound webhook receiver."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.dependencies import RuntimeContainer, get_runtime_container
from app.core.logging import get_logger
from app.core.pii import sanitize_exception_message
from app.integrations.tms.base import TMSError, TMSNotFoundError
from app.workers.outreach_worker import OutreachWorker
from app.workers.runner import run_worker_cycle

logger = get_logger(__name__)

router = APIRouter(tags=["automation"])


def _verify_bearer(auth_header: str | None, expected: str) -> bool:
    if not expected or not auth_header or not auth_header.startswith("Bearer "):
        return False
    token = auth_header[len("Bearer ") :].strip()
    return hmac.compare_digest(token, expected)


@router.post("/api/cron/worker-cycle")
def cron_worker_cycle(
    request: Request,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Scheduled worker cycle triggered by Vercel Schedules with CRON_SECRET Bearer auth."""
    if not _verify_bearer(request.headers.get("authorization"), settings.cron_secret):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized cron")

    summary = run_worker_cycle(
        db=db,
        container=container,
        max_pages=2,
        max_outreach_batches=2,
        batch_size=settings.outreach_batch_size,
        reminder_batch_limit=40,
    )
    logger.info(
        "Cron worker cycle completed: events_created=%s dispatched=%s",
        summary["poller"]["events_created"],
        summary["outreach"]["dispatched_count"],
    )
    return {"ok": True, **summary}


@router.post("/api/webhooks/tms")
async def tms_webhook_receiver(
    request: Request,
    db: Session = Depends(get_db),
    container: RuntimeContainer = Depends(get_runtime_container),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Receive TMS ndr.created push notification, corroborate with TMS, and enqueue outreach."""
    if settings.tms_webhook_secret:
        header_secret = request.headers.get("x-webhook-secret", "").strip()
        bearer_ok = _verify_bearer(
            request.headers.get("authorization"), settings.tms_webhook_secret
        )
        header_ok = bool(header_secret) and hmac.compare_digest(
            header_secret, settings.tms_webhook_secret
        )
        if not (bearer_ok or header_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook secret"
            )

    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON webhook payload"
        ) from exc

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Webhook body must be a JSON object"
        )

    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    awb = str(payload.get("awb") or data_obj.get("awb") or "").strip()
    if not awb:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Missing AWB in webhook payload"
        )

    api_key = settings.tms_api_key
    try:
        ndr_dto = container.tms_service.get_latest_ndr_for_awb(api_key, awb)
        if ndr_dto is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Authoritative open NDR not found on TMS for {awb}",
            )
    except TMSNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TMSError as exc:
        logger.warning(
            "Webhook TMS verification failed for %s: %s",
            awb,
            sanitize_exception_message(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to verify NDR event against TMS",
        ) from exc

    created_ev, _ = container.tms_service._persist_ndr_event(db, ndr_dto)
    db.commit()

    out = OutreachWorker(
        dispatcher=container.outreach_dispatcher,
        clock=container.clock,
    ).run_once(
        db,
        batch_size=settings.outreach_batch_size,
        api_key=api_key,
    )
    return {
        "received": True,
        "awb": ndr_dto.awb,
        "ndr_id": ndr_dto.ndr_id,
        "verified_from_tms": True,
        "event_created": created_ev,
        "jobs_created": out.scan.jobs_created,
        "dispatched_count": out.dispatch.dispatched_count,
    }
