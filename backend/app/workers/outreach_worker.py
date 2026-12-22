"""Durable outreach worker leasing outbox jobs and dispatching safely."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.clock import Clock, SystemClock
from app.services.outreach_service import (
    OutreachDispatcherService,
    OutreachDispatchResult,
    OutreachScanReport,
)


@dataclass(frozen=True)
class OutreachWorkerRunResult:
    scan: OutreachScanReport
    dispatch: OutreachDispatchResult


class OutreachWorker:
    """Evaluates newly ingested NDRs, creates durable jobs, and dispatches bounded batches."""

    def __init__(
        self,
        dispatcher: OutreachDispatcherService,
        clock: Clock | None = None,
    ) -> None:
        self._dispatcher = dispatcher
        self._clock = clock or SystemClock()
        self._worker_id = f"outreach-{uuid.uuid4().hex[:8]}"

    def run_once(
        self,
        db: Session,
        *,
        batch_size: int = 20,
        brand: str | None = None,
        dry_run: bool = False,
        api_key: str | None = None,
    ) -> OutreachWorkerRunResult:
        scan = self._dispatcher.scan_and_enqueue(
            db, brand=brand, limit=None if dry_run else batch_size, dry_run=dry_run
        )
        dispatch = self._dispatcher.dispatch_pending_jobs(
            db,
            batch_size=batch_size,
            brand=brand,
            dry_run=dry_run,
            worker_id=self._worker_id,
            api_key=api_key,
        )
        return OutreachWorkerRunResult(scan=scan, dispatch=dispatch)
