import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock, SystemClock
from app.core.logging import get_logger
from app.core.pii import sanitize_exception_message
from app.models.entities import NdrEvent, PollingCheckpoint
from app.services.outreach_service import OutreachDispatcherService
from app.services.tms_service import ReliableTMSService

logger = get_logger(__name__)


@dataclass(frozen=True)
class PollingRunResult:
    acquired: bool
    pages_fetched: int
    events_created: int
    resumed_from_page: int
    completed_full_sweep: bool
    skipped_reason: str | None = None


class NdrPollingWorker:
    """Durable, checkpointed, lease-locked NDR polling worker."""

    def __init__(
        self,
        tms_service: ReliableTMSService,
        clock: Clock | None = None,
        job_name: str = "ndr_poller",
        lease_seconds: int = 120,
        page_size: int = 50,
        outreach_dispatcher: OutreachDispatcherService | None = None,
    ) -> None:
        self._tms = tms_service
        self._clock = clock or SystemClock()
        self._job_name = job_name
        self._lease_seconds = lease_seconds
        self._page_size = page_size
        self._outreach_dispatcher = outreach_dispatcher
        self._worker_id = f"worker-{uuid.uuid4().hex[:8]}"

    def _ensure_checkpoint(self, db: Session) -> PollingCheckpoint:
        cp = db.scalar(
            select(PollingCheckpoint).where(PollingCheckpoint.job_name == self._job_name)
        )
        if cp is not None:
            return cp
        try:
            with db.begin_nested():
                cp = PollingCheckpoint(
                    job_name=self._job_name, status="IDLE", last_completed_page=0
                )
                db.add(cp)
                db.flush()
            db.commit()
            return cp
        except IntegrityError:
            cp = db.scalar(
                select(PollingCheckpoint).where(PollingCheckpoint.job_name == self._job_name)
            )
            assert cp is not None
            return cp

    def run_once(
        self,
        db: Session,
        api_key: str,
        max_pages: int | None = None,
    ) -> PollingRunResult:
        """Acquire exclusive lease, resume from checkpoint, and ingest NDR pages."""
        self._ensure_checkpoint(db)
        now = self._clock.now()

        cp = db.scalar(
            select(PollingCheckpoint)
            .where(PollingCheckpoint.job_name == self._job_name)
            .with_for_update(skip_locked=True)
        )
        if cp is None:
            return PollingRunResult(
                acquired=False,
                pages_fetched=0,
                events_created=0,
                resumed_from_page=0,
                completed_full_sweep=False,
                skipped_reason="ROW_LOCKED",
            )

        if cp.status == "RUNNING" and cp.lock_expires_at and cp.lock_expires_at > now:
            db.commit()
            return PollingRunResult(
                acquired=False,
                pages_fetched=0,
                events_created=0,
                resumed_from_page=cp.last_completed_page,
                completed_full_sweep=False,
                skipped_reason="ACTIVE_LEASE_HELD",
            )

        start_page = cp.last_completed_page + 1
        cp.status = "RUNNING"
        cp.locked_by = self._worker_id
        cp.lock_expires_at = now + timedelta(seconds=self._lease_seconds)
        cp.last_run_started_at = now
        cp.last_error = None
        db.commit()

        pages_fetched = 0
        events_created = 0
        page = start_page
        completed_full_sweep = False

        try:
            while True:
                batch = self._tms._call_with_retry(
                    api_key,
                    lambda p=page: self._tms._adapter.list_ndr_events(
                        api_key, page=p, page_size=self._page_size
                    ),
                )
                pages_fetched += 1
                page_events_created = 0
                last_ndr_id: str | None = None
                page_ndr_ids = [d.ndr_id for d in batch.items]
                existing_ndr_ids = (
                    set(
                        db.scalars(
                            select(NdrEvent.ndr_id).where(NdrEvent.ndr_id.in_(page_ndr_ids))
                        ).all()
                    )
                    if page_ndr_ids
                    else set()
                )
                for dto in batch.items:
                    if dto.ndr_id not in existing_ndr_ids:
                        created_ev, _ = self._tms._persist_ndr_event(db, dto)
                        if created_ev:
                            events_created += 1
                            page_events_created += 1
                            existing_ndr_ids.add(dto.ndr_id)
                    last_ndr_id = dto.ndr_id

                cp = db.scalar(
                    select(PollingCheckpoint)
                    .where(PollingCheckpoint.job_name == self._job_name)
                    .with_for_update()
                )
                assert cp is not None
                cp.last_completed_page = page
                if last_ndr_id:
                    cp.last_ndr_id = last_ndr_id
                cp.total_events_ingested += page_events_created
                cp.lock_expires_at = self._clock.now() + timedelta(seconds=self._lease_seconds)
                db.commit()

                if not batch.has_next:
                    completed_full_sweep = True
                    break
                if max_pages is not None and pages_fetched >= max_pages:
                    break
                page += 1

            cp = db.scalar(
                select(PollingCheckpoint)
                .where(PollingCheckpoint.job_name == self._job_name)
                .with_for_update()
            )
            assert cp is not None
            if completed_full_sweep:
                cp.last_completed_page = 0
                cp.status = "IDLE"
                cp.last_run_completed_at = self._clock.now()
            else:
                # Partial bounded run paused cleanly for resume on next invocation
                cp.status = "PAUSED"
            cp.locked_by = None
            cp.lock_expires_at = None
            db.commit()
            if self._outreach_dispatcher is not None and events_created > 0:
                self._outreach_dispatcher.scan_and_enqueue(db, dry_run=False)
        except Exception as exc:
            db.rollback()
            cp = db.scalar(
                select(PollingCheckpoint)
                .where(PollingCheckpoint.job_name == self._job_name)
                .with_for_update()
            )
            if cp is not None:
                cp.status = "FAILED"
                cp.locked_by = None
                cp.lock_expires_at = None
                cp.last_error = sanitize_exception_message(exc)
                db.commit()
            raise

        logger.info(
            "Poller run complete: start_page=%d pages=%d created=%d full=%s",
            start_page,
            pages_fetched,
            events_created,
            completed_full_sweep,
        )
        return PollingRunResult(
            acquired=True,
            pages_fetched=pages_fetched,
            events_created=events_created,
            resumed_from_page=start_page,
            completed_full_sweep=completed_full_sweep,
        )
