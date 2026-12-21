from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from redis import Redis
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.core.clock import FrozenClock
from app.integrations.tms import (
    MockFaultConfig,
    MockTMSClient,
    TMSAdapter,
    TMSDuplicateOperationError,
    TMSTransientError,
)
from app.integrations.tms.rate_limiter import InMemoryRateLimiter, RedisRateLimiter
from app.models import NdrEvent, Shipment, TmsOperation
from app.models.enums import TmsOperationStatus
from app.services.tms_service import ReliableTMSService


class _NoLookupAdapterWrapper(TMSAdapter):
    """Wrap MockTMSClient without exposing Mock-only `lookup_operation`."""

    def __init__(self, inner: MockTMSClient) -> None:
        self._inner = inner

    def list_ndr_events(self, api_key: str, page: int = 1, page_size: int = 50):
        return self._inner.list_ndr_events(api_key, page=page, page_size=page_size)

    def get_shipment(self, api_key: str, awb: str):
        return self._inner.get_shipment(api_key, awb)

    def check_pincode(self, api_key: str, pincode: str):
        return self._inner.check_pincode(api_key, pincode)

    def schedule_reattempt(self, api_key: str, request, idempotency_key: str):
        return self._inner.schedule_reattempt(api_key, request, idempotency_key)

    def update_address(self, api_key: str, request, idempotency_key: str):
        return self._inner.update_address(api_key, request, idempotency_key)

    def create_payment_link(self, api_key: str, request, idempotency_key: str):
        return self._inner.create_payment_link(api_key, request, idempotency_key)

    def mark_rto(self, api_key: str, request, idempotency_key: str):
        return self._inner.mark_rto(api_key, request, idempotency_key)

    def opt_out(self, api_key: str, request, idempotency_key: str):
        return self._inner.opt_out(api_key, request, idempotency_key)


def _make_service(
    adapter: TMSAdapter, clock: FrozenClock, max_retries: int = 2
) -> ReliableTMSService:
    return ReliableTMSService(
        adapter=adapter,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        max_retries=max_retries,
        base_backoff_seconds=0.01,
        clock=clock,
        sleep_fn=lambda _: None,
    )


def test_concurrent_identical_write_requests(
    test_engine, db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    service = _make_service(mock_tms, frozen_monday_clock)
    service.ingest_all_ndr_events(db_session, api_key="k")

    SessionFactory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    target_date = frozen_monday_clock.today() + timedelta(days=1)

    def worker():
        with SessionFactory() as s:
            return service.schedule_reattempt(
                db=s,
                api_key="k",
                awb="DLVTEST1001",
                scheduled_date=target_date,
                slot="morning",
                idempotency_key="SAME-KEY-1",
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker)
        f2 = pool.submit(worker)
        r1, r2 = f1.result(), f2.result()

    assert r1.verified is True
    assert r2.verified is True
    count = db_session.scalar(select(func.count(TmsOperation.id)))
    assert count == 1


def test_concurrent_different_requests_same_shipment_prevent_duplicate(
    test_engine, db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    service = _make_service(mock_tms, frozen_monday_clock)
    service.ingest_all_ndr_events(db_session, api_key="k")

    SessionFactory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    target_date = frozen_monday_clock.today() + timedelta(days=1)

    def worker(idx: int):
        with SessionFactory() as s:
            return service.schedule_reattempt(
                db=s,
                api_key="k",
                awb="DLVTEST1001",
                scheduled_date=target_date,
                slot="afternoon",
                idempotency_key=f"DIFF-KEY-{idx}",
            )

    results = []
    errors = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, 1), pool.submit(worker, 2)]
        for fut in futures:
            try:
                results.append(fut.result())
            except TMSDuplicateOperationError as exc:
                errors.append(exc)

    assert len(results) == 1
    assert len(errors) == 1
    assert db_session.scalar(select(func.count(TmsOperation.id))) == 1


def test_concurrent_duplicate_ingestion(test_engine, sample_ndr_events, frozen_monday_clock):
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    service = _make_service(mock_tms, frozen_monday_clock)
    SessionFactory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    def ingest_worker():
        with SessionFactory() as s:
            return service.ingest_all_ndr_events(s, api_key="k")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(ingest_worker)
        f2 = pool.submit(ingest_worker)
        f1.result()
        f2.result()

    with SessionFactory() as check_session:
        assert check_session.scalar(select(func.count(Shipment.id))) == 3
        assert check_session.scalar(select(func.count(NdrEvent.id))) == 3


def test_redis_unavailability_falls_back_safely():
    unreachable_redis = Redis(host="127.0.0.1", port=6399, socket_connect_timeout=0.1)
    limiter = RedisRateLimiter(
        redis_client=unreachable_redis,
        max_requests=2,
        window_seconds=60.0,
        sleep_fn=lambda _: None,
    )
    assert limiter.acquire("fallback-key") == 0.0
    assert limiter.acquire("fallback-key") == 0.0
    unreachable_redis.close()


def test_retry_exhaustion_marks_operation_failed(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500, fail_next_writes_500=10),
        clock=frozen_monday_clock,
    )
    service = _make_service(mock_tms, frozen_monday_clock, max_retries=2)
    service.ingest_all_ndr_events(db_session, api_key="k")

    with pytest.raises(TMSTransientError):
        service.schedule_reattempt(
            db=db_session,
            api_key="k",
            awb="DLVTEST1001",
            scheduled_date=frozen_monday_clock.today() + timedelta(days=1),
            slot="evening",
            idempotency_key="RETRY-EXHAUST-1",
        )

    op = db_session.scalar(
        select(TmsOperation).where(TmsOperation.idempotency_key == "RETRY-EXHAUST-1")
    )
    assert op is not None
    assert op.status == TmsOperationStatus.FAILED


def test_database_rollback_leaves_no_partial_records(db_session, sample_ndr_events):
    try:
        db_session.add(
            Shipment(
                awb="ROLLBACK-AWB",
                brand="boAt",
                payment_mode="COD",
                cod_amount=500,
                customer_name="Temp",
                customer_phone="9876543210",
                customer_phone_hash="abc",
                customer_phone_masked="******3210",
                address_line1="123 Road",
                address_city="Delhi",
                address_pincode="110016",
                items=[],
            )
        )
        db_session.flush()
        raise RuntimeError("Simulated downstream failure before commit")
    except RuntimeError:
        db_session.rollback()

    assert db_session.scalar(select(Shipment).where(Shipment.awb == "ROLLBACK-AWB")) is None


def test_ambiguous_write_unchanged_and_stale_matching_state_and_legit_second_address(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    wrapper = _NoLookupAdapterWrapper(mock_tms)
    service = _make_service(wrapper, frozen_monday_clock)
    service.ingest_all_ndr_events(db_session, api_key="k")

    # Case A: Unchanged state (lost before TMS commit, no lookup_operation)
    mock_tms.faults.lose_next_writes_before_commit = 1
    res_unchanged = service.schedule_reattempt(
        db=db_session,
        api_key="k",
        awb="DLVTEST1001",
        scheduled_date=frozen_monday_clock.today() + timedelta(days=1),
        slot="morning",
        idempotency_key="AMB-UNCHANGED",
    )
    assert res_unchanged.verified is False
    assert res_unchanged.requires_human_review is True
    assert res_unchanged.operation.status == TmsOperationStatus.AMBIGUOUS

    # Case B: Legitimate first address update succeeds (VERIFIED)
    addr1 = service.update_address(
        db=db_session,
        api_key="k",
        awb="DLVTEST1002",
        line1="Flat 101, Rose Villa",
        landmark="SBI ATM",
        pincode="110016",
        idempotency_key="ADDR-1",
    )
    assert addr1.verified is True

    # Case C: Legitimate second address update is NOT blocked by VERIFIED index,
    # AND when the second write fails before commit with identical target (stale matching state),
    # reconciliation MUST NOT falsely confirm success without lookup_operation!
    mock_tms.faults.lose_next_writes_before_commit = 1
    addr2 = service.update_address(
        db=db_session,
        api_key="k",
        awb="DLVTEST1002",
        line1="Flat 101, Rose Villa",
        landmark="SBI ATM",
        pincode="110016",
        idempotency_key="ADDR-2-STALE",
    )
    assert addr2.verified is False
    assert addr2.requires_human_review is True
    assert addr2.operation.status == TmsOperationStatus.AMBIGUOUS
    assert addr2.operation.idempotency_key == "ADDR-2-STALE"
