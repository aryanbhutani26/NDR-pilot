"""Eligibility evaluation, global opt-out enforcement, and durable outreach outbox."""

from __future__ import annotations

import random
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import Clock, SystemClock
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.pii import sanitize_exception_message
from app.integrations.messaging import (
    MessagingAmbiguousError,
    MessagingPermanentError,
    MessagingTransientError,
    WhatsAppProvider,
    WhatsAppReceiptDTO,
    WhatsAppSendRequest,
    WhatsAppSendResult,
)
from app.integrations.tms.rate_limiter import InMemoryRateLimiter, RateLimiter
from app.models.entities import (
    BrandConfig,
    Conversation,
    CustomerOptOut,
    Message,
    NdrEvent,
    OutreachJob,
    Shipment,
    ShipmentTimelineEvent,
)
from app.models.enums import (
    ConversationState,
    OutreachJobStatus,
    ShipmentStatus,
    TimelineActor,
)
from app.services.brand_config import (
    BrandConfigService,
    BrandPolicyValidationError,
    ResolvedBrandPolicy,
)
from app.services.conversation_service import ConversationService

logger = get_logger(__name__)


@dataclass
class _ScanPrefetchCache:
    latest_ndr_by_ship: dict[uuid.UUID, tuple[object, int, str]]
    conv_ndr_ids: set[uuid.UUID]
    jobs_by_ndr_id: dict[uuid.UUID, OutreachJob]
    opted_out_hashes: set[str]
    ship_convs: dict[uuid.UUID, list[Conversation]]
    brand_rows: dict[str, BrandConfig]
    brand_policies: dict[str, ResolvedBrandPolicy | Exception]
    active_customer_hashes: set[str]

_TERMINAL_OR_PROGRESSED_STATUS_REASONS: dict[ShipmentStatus, str] = {
    ShipmentStatus.DELIVERED_RESCUED: "SHIPMENT_ALREADY_DELIVERED",
    ShipmentStatus.RTO_CONFIRMED: "SHIPMENT_RTO_CONFIRMED",
    ShipmentStatus.OPTED_OUT: "SHIPMENT_OPTED_OUT",
    ShipmentStatus.HUMAN_REVIEW: "SHIPMENT_HUMAN_REVIEW",
    ShipmentStatus.CONTACTED: "ALREADY_CONTACTED",
    ShipmentStatus.REATTEMPT_SCHEDULED: "SHIPMENT_ALREADY_PROGRESSED",
    ShipmentStatus.ADDRESS_UPDATED: "SHIPMENT_ALREADY_PROGRESSED",
    ShipmentStatus.PREPAID_LINK_SENT: "SHIPMENT_ALREADY_PROGRESSED",
}


@dataclass(frozen=True)
class EligibilityResult:
    eligible: bool
    skip_reason: str | None = None
    duplicate_customer_contact: bool = False
    resolved_language: str = "en"
    stale_superseded: bool = False
    already_contacted: bool = False
    already_queued: bool = False


@dataclass
class OutreachScanReport:
    dry_run: bool
    candidates_found: int = 0
    eligible_candidates: int = 0
    ineligible_candidates: int = 0
    skipped_by_reason: dict[str, int] = field(default_factory=dict)
    jobs_created: int = 0
    already_contacted: int = 0
    already_queued: int = 0
    stale_superseded_events: int = 0
    potential_duplicate_customer_contacts: int = 0


@dataclass
class OutreachDispatchResult:
    dry_run: bool
    reconciled_checked: int = 0
    reconciled_resolved: int = 0
    leased_jobs: int = 0
    dispatched_count: int = 0
    db_only_count: int = 0
    provider_accepted_count: int = 0
    delivered_count: int = 0
    skipped_count: int = 0
    retry_scheduled_count: int = 0
    ambiguous_count: int = 0
    provider_failures: int = 0


class OutreachEligibilityService:
    """Deterministic eligibility & suppression checks before outreach queuing or sending."""

    def __init__(self, brand_service: BrandConfigService | None = None) -> None:
        self._brands = brand_service or BrandConfigService()

    def evaluate_candidate(
        self,
        db: Session,
        ndr_event: NdrEvent,
        shipment: Shipment,
        *,
        seen_phone_hashes_in_batch: set[str] | None = None,
        cache: _ScanPrefetchCache | None = None,
    ) -> EligibilityResult:
        # 1. Check whether a newer NDR event supersedes this candidate on the same shipment
        if cache is not None:
            latest_key = cache.latest_ndr_by_ship.get(shipment.id)
            if latest_key is not None and latest_key > (
                ndr_event.attempted_at,
                ndr_event.attempt_no,
                str(ndr_event.id),
            ):
                return EligibilityResult(
                    eligible=False,
                    skip_reason="SUPERSEDED_BY_NEWER_NDR",
                    stale_superseded=True,
                )
        else:
            sibling_ndrs = db.scalars(
                select(NdrEvent).where(NdrEvent.shipment_id == shipment.id)
            ).all()
            for other in sibling_ndrs:
                if other.id == ndr_event.id:
                    continue
                if (other.attempted_at, other.attempt_no, str(other.id)) > (
                    ndr_event.attempted_at,
                    ndr_event.attempt_no,
                    str(ndr_event.id),
                ):
                    return EligibilityResult(
                        eligible=False,
                        skip_reason="SUPERSEDED_BY_NEWER_NDR",
                        stale_superseded=True,
                    )

        # 2. Check existing non-eval conversation for this specific NDR event
        if cache is not None:
            has_ndr_conv = ndr_event.id in cache.conv_ndr_ids
        else:
            has_ndr_conv = (
                db.scalar(
                    select(Conversation.id).where(
                        Conversation.ndr_event_id == ndr_event.id,
                        Conversation.is_eval.is_(False),
                    )
                )
                is not None
            )
        if has_ndr_conv:
            return EligibilityResult(
                eligible=False,
                skip_reason="EXISTING_CONVERSATION",
                already_contacted=True,
            )

        # 3. Check existing OutreachJob for this NDR event
        existing_job = (
            cache.jobs_by_ndr_id.get(ndr_event.id)
            if cache is not None
            else db.scalar(select(OutreachJob).where(OutreachJob.ndr_event_id == ndr_event.id))
        )
        if existing_job is not None:
            if existing_job.status in {
                OutreachJobStatus.PENDING,
                OutreachJobStatus.IN_FLIGHT,
                OutreachJobStatus.AMBIGUOUS,
            }:
                return EligibilityResult(
                    eligible=False,
                    skip_reason="ALREADY_QUEUED",
                    already_queued=True,
                )
            if existing_job.status in {
                OutreachJobStatus.DISPATCHED_DB_ONLY,
                OutreachJobStatus.PROVIDER_ACCEPTED,
                OutreachJobStatus.DELIVERED,
            }:
                return EligibilityResult(
                    eligible=False,
                    skip_reason="ALREADY_CONTACTED",
                    already_contacted=True,
                )
            if existing_job.status == OutreachJobStatus.FAILED_PERMANENT:
                return EligibilityResult(
                    eligible=False,
                    skip_reason="OUTREACH_FAILED_PERMANENT",
                )
            return EligibilityResult(
                eligible=False,
                skip_reason=existing_job.skip_reason or "ALREADY_SKIPPED",
            )

        # 4. Shipment-level and customer-global opt-out suppression
        if shipment.opted_out:
            return EligibilityResult(eligible=False, skip_reason="SHIPMENT_OPTED_OUT")

        is_global_opt_out = (
            shipment.customer_phone_hash in cache.opted_out_hashes
            if cache is not None
            else db.scalar(
                select(CustomerOptOut.id).where(
                    CustomerOptOut.customer_phone_hash == shipment.customer_phone_hash
                )
            )
            is not None
        )
        if is_global_opt_out:
            return EligibilityResult(eligible=False, skip_reason="CUSTOMER_GLOBAL_OPTED_OUT")

        # 5. Terminal / progressed shipment statuses
        if shipment.current_status != ShipmentStatus.NDR_OPEN:
            reason = _TERMINAL_OR_PROGRESSED_STATUS_REASONS.get(
                shipment.current_status, "SHIPMENT_NOT_OPEN"
            )
            return EligibilityResult(
                eligible=False,
                skip_reason=reason,
                already_contacted=reason in {"ALREADY_CONTACTED", "SHIPMENT_ALREADY_PROGRESSED"},
            )

        # 6. Active conversation or human takeover anywhere on this shipment
        ship_convs = (
            cache.ship_convs.get(shipment.id, [])
            if cache is not None
            else db.scalars(
                select(Conversation).where(
                    Conversation.shipment_id == shipment.id,
                    Conversation.is_eval.is_(False),
                )
            ).all()
        )
        for conv in ship_convs:
            if conv.human_takeover or conv.state == ConversationState.HUMAN_REVIEW:
                return EligibilityResult(eligible=False, skip_reason="HUMAN_TAKEOVER_ACTIVE")
            if conv.state not in {
                ConversationState.RESOLVED,
                ConversationState.CLOSED,
                ConversationState.OPTED_OUT,
            }:
                return EligibilityResult(
                    eligible=False,
                    skip_reason="EXISTING_CONVERSATION",
                    already_contacted=True,
                )

        # 7. Brand configuration active & language permitted
        brand_row = (
            cache.brand_rows.get(shipment.brand)
            if cache is not None
            else db.scalar(select(BrandConfig).where(BrandConfig.name == shipment.brand))
        )
        if brand_row is not None and not brand_row.active:
            return EligibilityResult(eligible=False, skip_reason="BRAND_INACTIVE")

        if cache is not None:
            cached_pol = cache.brand_policies.get(shipment.brand)
            if cached_pol is None:
                try:
                    cached_pol = self._brands.resolve_for_brand(db, shipment.brand)
                except BrandPolicyValidationError as exc:
                    cached_pol = exc
                cache.brand_policies[shipment.brand] = cached_pol
            if isinstance(cached_pol, Exception):
                return EligibilityResult(eligible=False, skip_reason="BRAND_POLICY_INVALID")
            policy = cached_pol
        else:
            try:
                policy = self._brands.resolve_for_brand(db, shipment.brand)
            except BrandPolicyValidationError:
                return EligibilityResult(eligible=False, skip_reason="BRAND_POLICY_INVALID")

        if shipment.preferred_language and not policy.is_language_supported(
            shipment.preferred_language
        ):
            return EligibilityResult(eligible=False, skip_reason="BRAND_LANGUAGE_RESTRICTED")

        resolved_lang = shipment.preferred_language or policy.default_language

        # 8. Potential duplicate customer contact across multiple shipments sharing phone hash
        duplicate_customer = False
        if (
            seen_phone_hashes_in_batch is not None
            and shipment.customer_phone_hash in seen_phone_hashes_in_batch
        ):
            duplicate_customer = True
        elif cache is not None:
            if shipment.customer_phone_hash in cache.active_customer_hashes:
                duplicate_customer = True
        else:
            other_ship_ids = db.scalars(
                select(Shipment.id).where(
                    Shipment.customer_phone_hash == shipment.customer_phone_hash,
                    Shipment.id != shipment.id,
                )
            ).all()
            if other_ship_ids:
                active_other_conv = db.scalar(
                    select(Conversation.id).where(
                        Conversation.shipment_id.in_(other_ship_ids),
                        Conversation.is_eval.is_(False),
                    )
                )
                active_other_job = db.scalar(
                    select(OutreachJob.id).where(
                        OutreachJob.shipment_id.in_(other_ship_ids),
                        OutreachJob.status.in_(
                            [
                                OutreachJobStatus.PENDING,
                                OutreachJobStatus.IN_FLIGHT,
                                OutreachJobStatus.AMBIGUOUS,
                                OutreachJobStatus.DISPATCHED_DB_ONLY,
                                OutreachJobStatus.PROVIDER_ACCEPTED,
                                OutreachJobStatus.DELIVERED,
                            ]
                        ),
                    )
                )
                if active_other_conv is not None or active_other_job is not None:
                    duplicate_customer = True

        if seen_phone_hashes_in_batch is not None:
            seen_phone_hashes_in_batch.add(shipment.customer_phone_hash)

        return EligibilityResult(
            eligible=True,
            duplicate_customer_contact=duplicate_customer,
            resolved_language=resolved_lang,
        )


class OutreachDispatcherService:
    """Durable outbox queuing, leased dispatch, backoff/jitter retry, and reconciliation."""

    def __init__(
        self,
        conversation_service: ConversationService,
        messaging_provider: WhatsAppProvider,
        eligibility_service: OutreachEligibilityService | None = None,
        rate_limiter: RateLimiter | None = None,
        clock: Clock | None = None,
        settings: Settings | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self._conv = conversation_service
        self._provider = messaging_provider
        self._eligibility = eligibility_service or OutreachEligibilityService()
        self._settings = settings or get_settings()
        self._rate_limiter = rate_limiter or InMemoryRateLimiter(
            max_requests=self._settings.outreach_rate_limit_per_min
        )
        self._clock = clock or SystemClock()
        self._sleep = sleep_fn
        self._rng = rng or random.Random(42)

    def _build_scan_cache(
        self, db: Session, rows: list[tuple[NdrEvent, Shipment]]
    ) -> _ScanPrefetchCache:
        latest_ndr_by_ship: dict[uuid.UUID, tuple[object, int, str]] = {}
        for ndr_ev, _ in rows:
            cand = (ndr_ev.attempted_at, ndr_ev.attempt_no, str(ndr_ev.id))
            prev = latest_ndr_by_ship.get(ndr_ev.shipment_id)
            if prev is None or cand > prev:
                latest_ndr_by_ship[ndr_ev.shipment_id] = cand

        all_convs = db.scalars(
            select(Conversation).where(Conversation.is_eval.is_(False))
        ).all()
        conv_ndr_ids = {c.ndr_event_id for c in all_convs}
        ship_convs: dict[uuid.UUID, list[Conversation]] = {}
        active_ship_ids: set[uuid.UUID] = set()
        for c in all_convs:
            ship_convs.setdefault(c.shipment_id, []).append(c)
            active_ship_ids.add(c.shipment_id)

        all_jobs = db.scalars(select(OutreachJob)).all()
        jobs_by_ndr_id = {j.ndr_event_id: j for j in all_jobs}
        for j in all_jobs:
            if j.status in {
                OutreachJobStatus.PENDING,
                OutreachJobStatus.IN_FLIGHT,
                OutreachJobStatus.AMBIGUOUS,
                OutreachJobStatus.DISPATCHED_DB_ONLY,
                OutreachJobStatus.PROVIDER_ACCEPTED,
                OutreachJobStatus.DELIVERED,
            }:
                active_ship_ids.add(j.shipment_id)

        opted_out_hashes = set(db.scalars(select(CustomerOptOut.customer_phone_hash)).all())
        brand_rows = {b.name: b for b in db.scalars(select(BrandConfig)).all()}
        active_customer_hashes = (
            set(
                db.scalars(
                    select(Shipment.customer_phone_hash).where(Shipment.id.in_(active_ship_ids))
                ).all()
            )
            if active_ship_ids
            else set()
        )
        return _ScanPrefetchCache(
            latest_ndr_by_ship=latest_ndr_by_ship,
            conv_ndr_ids=conv_ndr_ids,
            jobs_by_ndr_id=jobs_by_ndr_id,
            opted_out_hashes=opted_out_hashes,
            ship_convs=ship_convs,
            brand_rows=brand_rows,
            brand_policies={},
            active_customer_hashes=active_customer_hashes,
        )

    def scan_and_enqueue(
        self,
        db: Session,
        *,
        brand: str | None = None,
        limit: int | None = None,
        dry_run: bool = False,
    ) -> OutreachScanReport:
        """Scan NDR events for eligibility and enqueue durable OutreachJob outbox records."""
        report = OutreachScanReport(dry_run=dry_run)
        stmt = (
            select(NdrEvent, Shipment)
            .join(Shipment, Shipment.id == NdrEvent.shipment_id)
            .order_by(NdrEvent.attempted_at.desc(), NdrEvent.attempt_no.desc())
        )
        if brand:
            stmt = stmt.where(Shipment.brand == brand)

        raw_rows = [(ndr_ev, ship) for ndr_ev, ship in db.execute(stmt).all()]
        cache = self._build_scan_cache(db, raw_rows)
        skip_counts: Counter[str] = Counter()
        seen_hashes: set[str] = set()
        now = self._clock.now()

        for ndr_ev, ship in raw_rows:
            report.candidates_found += 1
            res = self._eligibility.evaluate_candidate(
                db,
                ndr_ev,
                ship,
                seen_phone_hashes_in_batch=seen_hashes,
                cache=cache,
            )
            if res.duplicate_customer_contact:
                report.potential_duplicate_customer_contacts += 1

            if not res.eligible:
                report.ineligible_candidates += 1
                reason = res.skip_reason or "INELIGIBLE"
                skip_counts[reason] += 1
                if res.already_contacted:
                    report.already_contacted += 1
                if res.already_queued:
                    report.already_queued += 1
                if res.stale_superseded:
                    report.stale_superseded_events += 1
                continue

            report.eligible_candidates += 1
            if dry_run:
                continue
            if limit is not None and report.jobs_created >= limit:
                continue

            idem_key = f"OUTREACH:{ship.awb}:{ndr_ev.ndr_id}"
            try:
                with db.begin_nested():
                    job = OutreachJob(
                        idempotency_key=idem_key,
                        shipment_id=ship.id,
                        ndr_event_id=ndr_ev.id,
                        awb=ship.awb,
                        brand=ship.brand,
                        status=OutreachJobStatus.PENDING,
                        attempt_count=0,
                        max_attempts=self._settings.outreach_max_attempts,
                        next_attempt_at=now,
                        delivery_status="PENDING",
                    )
                    db.add(job)
                    db.add(
                        ShipmentTimelineEvent(
                            shipment_id=ship.id,
                            awb=ship.awb,
                            event_type="OUTREACH_QUEUED",
                            actor=TimelineActor.SYSTEM,
                            operation_ref=idem_key,
                            summary=f"Queued durable outreach job ({ndr_ev.ndr_id})",
                            metadata_json={"ndr_id": ndr_ev.ndr_id, "dry_run": False},
                        )
                    )
                    db.flush()
                report.jobs_created += 1
            except IntegrityError:
                report.already_queued += 1

        if not dry_run and report.jobs_created > 0:
            db.commit()

        report.skipped_by_reason = dict(skip_counts)
        return report

    def dispatch_pending_jobs(
        self,
        db: Session,
        *,
        batch_size: int = 20,
        brand: str | None = None,
        dry_run: bool = False,
        worker_id: str | None = None,
        api_key: str | None = None,
    ) -> OutreachDispatchResult:
        """Reconcile uncertain sends, then lease and dispatch up to `batch_size` due jobs."""
        result = OutreachDispatchResult(dry_run=dry_run)
        if dry_run:
            return result

        active_worker = worker_id or f"outreach-{uuid.uuid4().hex[:8]}"
        tms_key = api_key or self._settings.tms_api_key
        now = self._clock.now()

        # Phase 1: Recover expired IN_FLIGHT leases and reconcile AMBIGUOUS sends first
        recover_stmt = (
            select(OutreachJob)
            .where(
                (OutreachJob.status == OutreachJobStatus.AMBIGUOUS)
                | (
                    (OutreachJob.status == OutreachJobStatus.IN_FLIGHT)
                    & (OutreachJob.lock_expires_at.is_not(None))
                    & (OutreachJob.lock_expires_at <= now)
                )
            )
            .order_by(OutreachJob.updated_at.asc())
            .with_for_update(skip_locked=True)
            .limit(batch_size)
        )
        if brand:
            recover_stmt = recover_stmt.where(OutreachJob.brand == brand)

        stale_jobs = db.scalars(recover_stmt).all()
        for job in stale_jobs:
            result.reconciled_checked += 1
            if self._reconcile_uncertain_job(db, job, tms_key):
                result.reconciled_resolved += 1

        # Phase 2: Lease due PENDING jobs (bounded by batch_size)
        now = self._clock.now()
        due_stmt = (
            select(OutreachJob)
            .where(
                OutreachJob.status == OutreachJobStatus.PENDING,
                (OutreachJob.next_attempt_at.is_(None)) | (OutreachJob.next_attempt_at <= now),
            )
            .order_by(OutreachJob.created_at.asc())
            .with_for_update(skip_locked=True)
            .limit(batch_size)
        )
        if brand:
            due_stmt = due_stmt.where(OutreachJob.brand == brand)

        due_jobs = db.scalars(due_stmt).all()
        leased_ids: list[uuid.UUID] = []
        lease_expiry = now + timedelta(seconds=self._settings.outreach_lease_seconds)
        for job in due_jobs:
            job.status = OutreachJobStatus.IN_FLIGHT
            job.attempt_count += 1
            job.locked_by = active_worker
            job.lock_expires_at = lease_expiry
            leased_ids.append(job.id)
        db.commit()

        result.leased_jobs = len(leased_ids)

        for job_id in leased_ids:
            self._process_leased_job(db, job_id, tms_key, result)

        return result

    def _reconcile_uncertain_job(
        self, db: Session, job: OutreachJob, tms_key: str
    ) -> bool:
        receipt = self._provider.lookup_message_status(
            provider_message_id=job.provider_message_id,
            client_correlation_id=job.idempotency_key,
        )
        now = self._clock.now()
        job.locked_by = None
        job.lock_expires_at = None

        if receipt is not None:
            if receipt.delivery_status in {"ACCEPTED", "DELIVERED"}:
                send_res = WhatsAppSendResult(
                    provider_name=self._provider.provider_name,
                    accepted=True,
                    delivered=receipt.delivery_status == "DELIVERED",
                    provider_message_id=receipt.provider_message_id,
                    delivery_status=receipt.delivery_status,
                    accepted_at=job.accepted_at or receipt.updated_at,
                    delivered_at=receipt.updated_at
                    if receipt.delivery_status == "DELIVERED"
                    else None,
                )
                conv_out = self._conv.start_conversation(
                    db=db,
                    awb=job.awb,
                    api_key=tms_key,
                    ndr_event_id=job.ndr_event_id,
                    send_result=send_res,
                )
                job.conversation_id = conv_out.conversation_id
                job.provider_name = send_res.provider_name
                job.provider_message_id = receipt.provider_message_id
                job.delivery_status = receipt.delivery_status
                job.accepted_at = send_res.accepted_at
                job.delivered_at = send_res.delivered_at
                job.last_error = None
                job.status = (
                    OutreachJobStatus.DELIVERED
                    if receipt.delivery_status == "DELIVERED"
                    else OutreachJobStatus.PROVIDER_ACCEPTED
                )
                db.add(
                    ShipmentTimelineEvent(
                        shipment_id=job.shipment_id,
                        awb=job.awb,
                        conversation_id=conv_out.conversation_id,
                        event_type="OUTREACH_RECONCILED",
                        actor=TimelineActor.WORKER,
                        operation_ref=receipt.provider_message_id,
                        summary=(
                            f"Reconciled uncertain outreach via provider lookup "
                            f"({receipt.delivery_status})"
                        ),
                    )
                )
                db.commit()
                return True

            if receipt.delivery_status == "FAILED":
                job.status = OutreachJobStatus.FAILED_PERMANENT
                job.delivery_status = "FAILED"
                job.last_error = sanitize_exception_message(
                    RuntimeError(receipt.error_code or "PROVIDER_DELIVERY_FAILED")
                )
                db.add(
                    ShipmentTimelineEvent(
                        shipment_id=job.shipment_id,
                        awb=job.awb,
                        event_type="OUTREACH_FAILED_PERMANENT",
                        actor=TimelineActor.WORKER,
                        operation_ref=receipt.provider_message_id,
                        summary="Reconciled provider delivery failure",
                    )
                )
                db.commit()
                return True

        # Receipt unavailable: only retry if provider guarantees client correlation idempotency
        if (
            job.status == OutreachJobStatus.IN_FLIGHT
            and self._provider.supports_client_idempotency
            and job.attempt_count < job.max_attempts
        ):
            job.status = OutreachJobStatus.PENDING
            job.next_attempt_at = now
            job.last_error = "LEASE_EXPIRED_REQUEUED_IDEMPOTENT"
            db.commit()
            return False

        job.status = OutreachJobStatus.AMBIGUOUS
        job.delivery_status = "AMBIGUOUS"
        if not job.last_error:
            job.last_error = "AWAITING_PROVIDER_RECEIPT_RECONCILIATION"
        db.commit()
        return False

    def _process_leased_job(
        self,
        db: Session,
        job_id: uuid.UUID,
        tms_key: str,
        result: OutreachDispatchResult,
    ) -> None:
        job = db.scalar(select(OutreachJob).where(OutreachJob.id == job_id).with_for_update())
        if job is None:
            return
        shipment = db.scalar(
            select(Shipment).where(Shipment.id == job.shipment_id).with_for_update()
        )
        ndr_ev = db.scalar(
            select(NdrEvent).where(NdrEvent.id == job.ndr_event_id).with_for_update()
        )
        if shipment is None or ndr_ev is None:
            job.status = OutreachJobStatus.SKIPPED
            job.delivery_status = "SKIPPED"
            job.skip_reason = "MISSING_SHIPMENT_OR_NDR"
            job.locked_by = None
            job.lock_expires_at = None
            db.commit()
            result.skipped_count += 1
            return

        # Pre-send suppression checks (STOP / Human Takeover / existing / superseded / brand)
        suppress_reason: str | None = None
        if shipment.opted_out or self._conv.is_customer_opted_out(
            db, shipment.customer_phone_hash
        ):
            suppress_reason = (
                "SHIPMENT_OPTED_OUT" if shipment.opted_out else "CUSTOMER_GLOBAL_OPTED_OUT"
            )
        else:
            existing_conv = db.scalar(
                select(Conversation).where(
                    Conversation.ndr_event_id == ndr_ev.id,
                    Conversation.is_eval.is_(False),
                )
            )
            if existing_conv is not None:
                job.conversation_id = existing_conv.id
                suppress_reason = "EXISTING_CONVERSATION"
            else:
                ship_convs = db.scalars(
                    select(Conversation).where(
                        Conversation.shipment_id == shipment.id,
                        Conversation.is_eval.is_(False),
                    )
                ).all()
                for c in ship_convs:
                    if c.human_takeover or c.state == ConversationState.HUMAN_REVIEW:
                        suppress_reason = "HUMAN_TAKEOVER_ACTIVE"
                        break
                    if c.state not in {
                        ConversationState.RESOLVED,
                        ConversationState.CLOSED,
                        ConversationState.OPTED_OUT,
                    }:
                        suppress_reason = "EXISTING_CONVERSATION"
                        break

        if suppress_reason is None and shipment.current_status != ShipmentStatus.NDR_OPEN:
            suppress_reason = _TERMINAL_OR_PROGRESSED_STATUS_REASONS.get(
                shipment.current_status, "SHIPMENT_NOT_OPEN"
            )

        if suppress_reason is None:
            eligibility = self._eligibility.evaluate_candidate(db, ndr_ev, shipment)
            # Note: job row itself exists (IN_FLIGHT) so ALREADY_QUEUED from self is expected
            if not eligibility.eligible and eligibility.skip_reason != "ALREADY_QUEUED":
                suppress_reason = eligibility.skip_reason

        if suppress_reason is not None:
            job.status = OutreachJobStatus.SKIPPED
            job.delivery_status = "SKIPPED"
            job.skip_reason = suppress_reason
            job.locked_by = None
            job.lock_expires_at = None
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=shipment.id,
                    awb=shipment.awb,
                    event_type="OUTREACH_SUPPRESSED",
                    actor=TimelineActor.WORKER,
                    operation_ref=job.idempotency_key,
                    summary=f"Outreach suppressed prior to send ({suppress_reason})",
                    metadata_json={"skip_reason": suppress_reason},
                )
            )
            db.commit()
            result.skipped_count += 1
            return

        _, lang, opener = self._conv.prepare_opener(db, shipment, ndr_ev)
        send_req = WhatsAppSendRequest(
            awb=shipment.awb,
            recipient_phone=shipment.customer_phone,
            recipient_phone_hash=shipment.customer_phone_hash,
            message_text=opener,
            language=lang,
            client_correlation_id=job.idempotency_key,
        )
        # Release DB row locks before invoking external WhatsApp provider
        db.commit()

        self._rate_limiter.acquire(self._provider.provider_name)
        try:
            send_res = self._provider.send_message(send_req)
        except MessagingAmbiguousError as exc:
            job = db.scalar(select(OutreachJob).where(OutreachJob.id == job_id).with_for_update())
            if job is not None:
                job.status = OutreachJobStatus.AMBIGUOUS
                job.delivery_status = "AMBIGUOUS"
                job.provider_name = self._provider.provider_name
                job.last_error = sanitize_exception_message(exc)
                job.locked_by = None
                job.lock_expires_at = None
                db.add(
                    ShipmentTimelineEvent(
                        shipment_id=job.shipment_id,
                        awb=job.awb,
                        event_type="OUTREACH_AMBIGUOUS",
                        actor=TimelineActor.WORKER,
                        operation_ref=job.idempotency_key,
                        summary=(
                            "Outreach response lost; marked AMBIGUOUS for lookup reconciliation"
                        ),
                    )
                )
                db.commit()
            result.ambiguous_count += 1
            return
        except MessagingPermanentError as exc:
            job = db.scalar(select(OutreachJob).where(OutreachJob.id == job_id).with_for_update())
            if job is not None:
                job.status = OutreachJobStatus.FAILED_PERMANENT
                job.delivery_status = "FAILED"
                job.provider_name = self._provider.provider_name
                job.last_error = sanitize_exception_message(exc)
                job.locked_by = None
                job.lock_expires_at = None
                db.add(
                    ShipmentTimelineEvent(
                        shipment_id=job.shipment_id,
                        awb=job.awb,
                        event_type="OUTREACH_FAILED_PERMANENT",
                        actor=TimelineActor.WORKER,
                        operation_ref=job.idempotency_key,
                        summary=f"Permanent provider failure ({exc.error_code})",
                    )
                )
                db.commit()
            result.provider_failures += 1
            return
        except MessagingTransientError as exc:
            now = self._clock.now()
            job = db.scalar(select(OutreachJob).where(OutreachJob.id == job_id).with_for_update())
            if job is not None:
                job.provider_name = self._provider.provider_name
                job.last_error = sanitize_exception_message(exc)
                job.locked_by = None
                job.lock_expires_at = None
                if job.attempt_count >= job.max_attempts:
                    job.status = OutreachJobStatus.FAILED_PERMANENT
                    job.delivery_status = "FAILED"
                    db.add(
                        ShipmentTimelineEvent(
                            shipment_id=job.shipment_id,
                            awb=job.awb,
                            event_type="OUTREACH_FAILED_PERMANENT",
                            actor=TimelineActor.WORKER,
                            operation_ref=job.idempotency_key,
                            summary="Outreach retries exhausted after transient provider failures",
                        )
                    )
                    result.provider_failures += 1
                else:
                    max_jitter = self._settings.outreach_base_backoff_seconds * 0.25
                    jitter = self._rng.uniform(0.0, max_jitter)
                    exp_delay = self._settings.outreach_base_backoff_seconds * (
                        2 ** (job.attempt_count - 1)
                    )
                    backoff = max(exc.retry_after, exp_delay + jitter)
                    job.status = OutreachJobStatus.PENDING
                    job.next_attempt_at = now + timedelta(seconds=min(300.0, backoff))
                    db.add(
                        ShipmentTimelineEvent(
                            shipment_id=job.shipment_id,
                            awb=job.awb,
                            event_type="OUTREACH_RETRY_SCHEDULED",
                            actor=TimelineActor.WORKER,
                            operation_ref=job.idempotency_key,
                            summary=(
                                f"Transient error; retry scheduled (attempt {job.attempt_count})"
                            ),
                        )
                    )
                    result.retry_scheduled_count += 1
                db.commit()
            return

        # Provider send finished without error -> record conversation idempotently & bind job
        conv_out = self._conv.start_conversation(
            db=db,
            awb=send_req.awb,
            api_key=tms_key,
            ndr_event_id=job_id_to_ndr(db, job_id),
            send_result=send_res,
            opener_override=opener,
        )
        job = db.scalar(select(OutreachJob).where(OutreachJob.id == job_id).with_for_update())
        if job is not None:
            job.conversation_id = conv_out.conversation_id
            job.provider_name = send_res.provider_name
            job.provider_message_id = send_res.provider_message_id
            job.delivery_status = send_res.delivery_status
            job.accepted_at = send_res.accepted_at
            job.delivered_at = send_res.delivered_at
            job.last_error = None
            job.locked_by = None
            job.lock_expires_at = None
            if send_res.delivery_status == "DELIVERED":
                job.status = OutreachJobStatus.DELIVERED
                result.delivered_count += 1
            elif send_res.delivery_status == "ACCEPTED":
                job.status = OutreachJobStatus.PROVIDER_ACCEPTED
                result.provider_accepted_count += 1
            else:
                job.status = OutreachJobStatus.DISPATCHED_DB_ONLY
                result.db_only_count += 1
            result.dispatched_count += 1
            db.commit()

    def apply_delivery_receipt(self, db: Session, receipt: WhatsAppReceiptDTO) -> bool:
        """Apply an asynchronous provider acceptance/delivery receipt without rewriting content."""
        job = db.scalar(
            select(OutreachJob)
            .where(
                (OutreachJob.provider_message_id == receipt.provider_message_id)
                | (OutreachJob.idempotency_key == receipt.client_correlation_id)
            )
            .with_for_update()
        )
        if job is None:
            return False

        msg = db.scalar(
            select(Message).where(Message.provider_message_id == receipt.provider_message_id)
        )
        if receipt.delivery_status == "DELIVERED":
            job.status = OutreachJobStatus.DELIVERED
            job.delivery_status = "DELIVERED"
            job.delivered_at = receipt.updated_at
            if job.accepted_at is None:
                job.accepted_at = receipt.updated_at
            if msg is not None:
                msg.delivery_status = "DELIVERED"
                msg.delivered_at = receipt.updated_at
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=job.shipment_id,
                    awb=job.awb,
                    conversation_id=job.conversation_id,
                    event_type="WHATSAPP_DELIVERED",
                    actor=TimelineActor.SYSTEM,
                    operation_ref=receipt.provider_message_id,
                    summary="WhatsApp delivery receipt confirmed",
                )
            )
        elif receipt.delivery_status == "FAILED":
            job.status = OutreachJobStatus.FAILED_PERMANENT
            job.delivery_status = "FAILED"
            job.last_error = sanitize_exception_message(
                RuntimeError(receipt.error_code or "RECEIPT_FAILED")
            )
            if msg is not None:
                msg.delivery_status = "FAILED"
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=job.shipment_id,
                    awb=job.awb,
                    conversation_id=job.conversation_id,
                    event_type="WHATSAPP_DELIVERY_FAILED",
                    actor=TimelineActor.SYSTEM,
                    operation_ref=receipt.provider_message_id,
                    summary="WhatsApp delivery failed per provider receipt",
                )
            )
        db.commit()
        return True


def job_id_to_ndr(db: Session, job_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(select(OutreachJob.ndr_event_id).where(OutreachJob.id == job_id))
