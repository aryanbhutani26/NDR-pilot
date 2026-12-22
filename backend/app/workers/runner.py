import time

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.dependencies import get_runtime_container
from app.core.logging import configure_logging, get_logger
from app.workers import (
    NdrPollingWorker,
    OutreachWorker,
    ReconciliationWorker,
    ReminderWorker,
)

logger = get_logger(__name__)


def run_worker_cycle() -> None:
    settings = get_settings()
    container = get_runtime_container()
    dispatcher = container.outreach_dispatcher if settings.auto_enqueue_outreach_on_poll else None
    poller = NdrPollingWorker(
        tms_service=container.tms_service,
        clock=container.clock,
        outreach_dispatcher=dispatcher,
    )
    outreach = OutreachWorker(dispatcher=container.outreach_dispatcher, clock=container.clock)
    reminders = ReminderWorker(
        conversation_service=container.conversation_service, clock=container.clock
    )
    reconciler = ReconciliationWorker(tms_service=container.tms_service, clock=container.clock)

    with SessionLocal() as db:
        poller.run_once(db, api_key=settings.tms_api_key, max_pages=5)
        outreach.run_once(
            db,
            batch_size=settings.outreach_batch_size,
            api_key=settings.tms_api_key,
        )
        reminders.run_once(db)
        reconciler.run_once(db, api_key=settings.tms_api_key)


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
