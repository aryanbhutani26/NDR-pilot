import time
from dataclasses import asdict
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.dependencies import RuntimeContainer, get_runtime_container
from app.core.logging import configure_logging, get_logger
from app.workers import (
    NdrPollingWorker,
    OutreachWorker,
    ReconciliationWorker,
    ReminderWorker,
)

logger = get_logger(__name__)


def run_worker_cycle(
    db: Session | None = None,
    *,
    container: RuntimeContainer | None = None,
    max_pages: int = 5,
    max_outreach_batches: int = 5,
    batch_size: int | None = None,
    reminder_batch_limit: int = 50,
) -> dict[str, Any]:
    """Execute one full poll -> enqueue/dispatch (in batches of 20) -> reminder -> reconcile."""
    cfg = container.settings if container is not None else get_settings()
    rt = container or get_runtime_container()
    eff_batch_size = max(1, batch_size or cfg.outreach_batch_size)
    dispatcher = rt.outreach_dispatcher if cfg.auto_enqueue_outreach_on_poll else None

    poller = NdrPollingWorker(
        tms_service=rt.tms_service,
        clock=rt.clock,
        outreach_dispatcher=dispatcher,
    )
    outreach = OutreachWorker(dispatcher=rt.outreach_dispatcher, clock=rt.clock)
    skip_db_only = cfg.messaging_mode == "db_only" and cfg.reminder_skip_db_only
    reminders = ReminderWorker(
        conversation_service=rt.conversation_service,
        clock=rt.clock,
        skip_db_only=skip_db_only,
    )
    reconciler = ReconciliationWorker(tms_service=rt.tms_service, clock=rt.clock)

    def _run_with_session(session: Session) -> dict[str, Any]:
        poll_res = poller.run_once(session, api_key=cfg.tms_api_key, max_pages=max_pages)

        batches_run = 0
        total_jobs_created = 0
        total_dispatched = 0
        total_skipped = 0
        total_db_only = 0
        total_accepted = 0
        total_delivered = 0
        total_ambiguous = 0
        total_failures = 0

        for _ in range(max(1, max_outreach_batches)):
            step = outreach.run_once(
                session,
                batch_size=eff_batch_size,
                api_key=cfg.tms_api_key,
            )
            batches_run += 1
            total_jobs_created += step.scan.jobs_created
            total_dispatched += step.dispatch.dispatched_count
            total_skipped += step.dispatch.skipped_count
            total_db_only += step.dispatch.db_only_count
            total_accepted += step.dispatch.provider_accepted_count
            total_delivered += step.dispatch.delivered_count
            total_ambiguous += step.dispatch.ambiguous_count
            total_failures += step.dispatch.provider_failures
            if (
                step.scan.jobs_created == 0
                and step.dispatch.dispatched_count == 0
                and step.dispatch.reconciled_checked == 0
            ):
                break

        rem_res = reminders.run_once(session, batch_limit=reminder_batch_limit)
        rec_res = reconciler.run_once(session, api_key=cfg.tms_api_key)

        return {
            "poller": asdict(poll_res),
            "outreach": {
                "batches_run": batches_run,
                "batch_size": eff_batch_size,
                "jobs_created": total_jobs_created,
                "dispatched_count": total_dispatched,
                "skipped_count": total_skipped,
                "db_only_count": total_db_only,
                "provider_accepted_count": total_accepted,
                "delivered_count": total_delivered,
                "ambiguous_count": total_ambiguous,
                "provider_failures": total_failures,
            },
            "reminders": asdict(rem_res),
            "reconciliation": asdict(rec_res),
        }

    if db is not None:
        return _run_with_session(db)

    with SessionLocal() as owned_db:
        return _run_with_session(owned_db)


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info("Starting Dellivery NDR Rescue background worker loop")
    while True:
        try:
            run_worker_cycle()
        except Exception as exc:
            logger.error("Worker cycle error: %s", type(exc).__name__)
        time.sleep(30)


if __name__ == "__main__":
    main()
