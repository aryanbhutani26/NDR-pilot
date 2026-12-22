import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.agent.safety import detect_pre_llm_safety
from app.core.clock import IST, FrozenClock
from app.integrations.llm import MockLLMProvider
from app.integrations.llm.schemas import ExtractedTurn, LLMUsage
from app.integrations.tms import MockFaultConfig, MockTMSClient
from app.integrations.tms.base import AddressDTO, CustomerDTO, ItemDTO, NDREventDTO
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.models import (
    Conversation,
    NdrEvent,
    PollingCheckpoint,
    ShipmentTimelineEvent,
    TmsOperation,
)
from app.models.enums import ConversationState, TmsOperationStatus
from app.services.conversation_service import ConversationService
from app.services.tms_service import ReliableTMSService
from app.workers import NdrPollingWorker, ReconciliationWorker, ReminderWorker
from tests.test_tms_reliability_edge_cases import _NoLookupAdapterWrapper


def test_stop_detection_multilingual_variants_and_no_false_positives():
    # Positives: casing, punctuation, whitespace, natural-language phrases in 4 languages
    positives = [
        "STOP",
        "  stop!! ",
        "Please stop sending messages",
        "unsubscribe",
        "stop bhejna band karo",
        "aur msg mat bhejo",
        "मैसेज बंद करो",
        "संदेश रोकें",
        "நிறுத்துங்கள்",
        "மெசேஜ் அனுப்புவதை நிறுத்து",
    ]
    for text in positives:
        assert detect_pre_llm_safety(text).trigger == "opt_out", f"Missed STOP: {text!r}"

    # Negatives: unrelated mentions of the word 'stop' must NOT opt out
    negatives = [
        "Near bus stop, Sector 21",
        "Bus stop ke paas, pincode 560038",
        "Please stop by after 5pm tomorrow",
        "Non-stop delivery works for me",
    ]
    for text in negatives:
        assert detect_pre_llm_safety(text).trigger is None, f"False STOP on: {text!r}"


def test_relative_dates_across_four_languages_and_sunday_window_never_writes_tms(
    db_session,
):
    # Friday 2026-12-18 -> +1 is Saturday Dec 19, +2 is Sunday Dec 20 (invalid!)
    friday_clock = FrozenClock(datetime(2026, 12, 18, 10, 0, 0, tzinfo=IST))
    events = [
        NDREventDTO(
            ndr_id=f"NDR-L-{idx}",
            awb=f"DLV-L-{idx}",
            brand="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="No answer",
            attempt_no=1,
            attempted_at=datetime(2026, 12, 18, 9, 45, 0, tzinfo=IST),
            payment_mode="COD",
            cod_amount=500,
            customer=CustomerDTO(name="Cust", phone=f"987654321{idx}", preferred_language=lang),
            address=AddressDTO(line1="10 MG Road", city="Mumbai", pincode="400021"),
            items=[ItemDTO(sku="S1", name="Item", qty=1)],
        )
        for idx, lang in enumerate(["en", "hinglish", "hi", "ta"])
    ]
    mock_tms = MockTMSClient(
        events=events, fault_config=MockFaultConfig(rate_limit_per_min=500), clock=friday_clock
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=friday_clock,
        sleep_fn=lambda _: None,
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    conv_svc = ConversationService(tms_svc, MockLLMProvider(), clock=friday_clock)

    sunday_phrases = [
        ("DLV-L-0", "Deliver day after tomorrow morning please"),
        ("DLV-L-1", "parso subah bhej do"),
        ("DLV-L-2", "परसों सुबह भेज दीजिए"),
        ("DLV-L-3", "நாளை மறுநாள் காலை வாருங்கள்"),
    ]
    for awb, phrase in sunday_phrases:
        start = conv_svc.start_conversation(db_session, awb, "k")
        turn = conv_svc.handle_customer_message(db_session, start.conversation_id, phrase, "k")
        assert turn.state == ConversationState.COLLECTING_INFO
        assert mock_tms.get_shipment("k", awb).status == "NDR_OPEN"
        assert db_session.scalar(select(func.count(TmsOperation.id))) == 0

    # Out-of-window date (+5 days) never reaches TMS (fresh event resets invalid-date counter)
    extra_ev = NDREventDTO(
        ndr_id="NDR-L-4",
        awb="DLV-L-4",
        brand="boAt",
        reason_code="CUSTOMER_NOT_REACHABLE",
        courier_remark="No answer",
        attempt_no=1,
        attempted_at=datetime(2026, 12, 18, 9, 45, 0, tzinfo=IST),
        payment_mode="COD",
        cod_amount=500,
        customer=CustomerDTO(name="Cust", phone="9876543219", preferred_language="en"),
        address=AddressDTO(line1="10 MG Road", city="Mumbai", pincode="400021"),
        items=[ItemDTO(sku="S1", name="Item", qty=1)],
    )
    tms_svc._persist_ndr_event(db_session, extra_ev)
    db_session.commit()
    start_en = conv_svc.start_conversation(db_session, "DLV-L-4", "k")
    out_turn = conv_svc.handle_customer_message(
        db_session, start_en.conversation_id, "Deliver on 2026-12-25 morning", "k"
    )
    assert out_turn.state == ConversationState.COLLECTING_INFO
    assert db_session.scalar(select(func.count(TmsOperation.id))) == 0


def test_concurrent_human_takeover_suppresses_in_flight_llm_reply(
    test_engine, db_session, sample_ndr_events, frozen_monday_clock
):
    entered_llm = threading.Event()
    allow_llm_finish = threading.Event()

    class SlowLLM(MockLLMProvider):
        def extract_turn(self, *args, **kwargs) -> ExtractedTurn:
            entered_llm.set()
            allow_llm_finish.wait(timeout=5.0)
            return ExtractedTurn(
                language="en",
                intent="reattempt",
                day_offset=1,
                slot="morning",
                usage=LLMUsage(input_tokens=30, output_tokens=20),
            )

    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=frozen_monday_clock,
        sleep_fn=lambda _: None,
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    conv_svc = ConversationService(tms_svc, SlowLLM(), clock=frozen_monday_clock)

    start = conv_svc.start_conversation(db_session, "DLVTEST1001", "k")
    SessionFactory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    def run_customer_turn():
        with SessionFactory() as s:
            return conv_svc.handle_customer_message(
                s, start.conversation_id, "Deliver tomorrow morning", "k"
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(run_customer_turn)
        assert entered_llm.wait(timeout=3.0)
        # Operator takes over WHILE LLM is still generating!
        with SessionFactory() as op_session:
            conv_svc.takeover_conversation(op_session, start.conversation_id, operator_id="ops-1")
        allow_llm_finish.set()
        result = fut.result()

    assert result.messages == []
    assert result.human_takeover is True
    assert result.state == ConversationState.HUMAN_REVIEW

    timeline = [
        e.event_type
        for e in db_session.scalars(
            select(ShipmentTimelineEvent).where(ShipmentTimelineEvent.awb == "DLVTEST1001")
        )
    ]
    assert "AUTOMATION_SUPPRESSED_TAKEOVER" in timeline


def test_poller_dropped_webhooks_restart_recovery_and_overlap_prevention(
    test_engine, db_session, frozen_monday_clock
):
    events = [
        NDREventDTO(
            ndr_id=f"NDR-P-{i:03d}",
            awb=f"DLV-P-{i:03d}",
            brand="Plum",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="No answer",
            attempt_no=1,
            attempted_at=frozen_monday_clock.now(),
            payment_mode="COD",
            cod_amount=499,
            customer=CustomerDTO(name="U", phone=f"9800000{i:03d}", preferred_language="en"),
            address=AddressDTO(line1="1 Road", city="Pune", pincode="411021"),
            items=[ItemDTO(sku="S", name="Item", qty=1)],
        )
        for i in range(12)
    ]
    mock_tms = MockTMSClient(
        events=events,
        fault_config=MockFaultConfig(rate_limit_per_min=500, dropped_webhook_probability=1.0),
        clock=frozen_monday_clock,
    )
    assert mock_tms.pop_pending_webhooks() == []

    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=frozen_monday_clock,
        sleep_fn=lambda _: None,
    )
    poller = NdrPollingWorker(tms_service=tms_svc, clock=frozen_monday_clock, page_size=5)

    # Run 1: fetch 1 page (5 events), simulates pause/restart after page 1
    r1 = poller.run_once(db_session, api_key="k", max_pages=1)
    assert r1.acquired is True
    assert r1.resumed_from_page == 1
    assert r1.events_created == 5
    assert r1.completed_full_sweep is False

    # Run 2: resumes automatically at page 2 and completes sweep (12 total events)
    r2 = poller.run_once(db_session, api_key="k")
    assert r2.acquired is True
    assert r2.resumed_from_page == 2
    assert r2.events_created == 7
    assert r2.completed_full_sweep is True
    assert db_session.scalar(select(func.count(NdrEvent.id))) == 12

    # Run 3: full re-poll creates 0 duplicate NDR events
    r3 = poller.run_once(db_session, api_key="k")
    assert r3.events_created == 0
    assert db_session.scalar(select(func.count(NdrEvent.id))) == 12

    # Simulate active lease held by another worker -> overlap prevented!
    cp = db_session.scalar(
        select(PollingCheckpoint).where(PollingCheckpoint.job_name == "ndr_poller")
    )
    cp.status = "RUNNING"
    cp.lock_expires_at = frozen_monday_clock.now() + timedelta(seconds=60)
    db_session.commit()

    overlap = poller.run_once(db_session, api_key="k")
    assert overlap.acquired is False
    assert overlap.skipped_reason == "ACTIVE_LEASE_HELD"

    # Lease expires (crash recovery) -> new poller recovers safely
    frozen_monday_clock.advance(seconds=120)
    recovered = poller.run_once(db_session, api_key="k")
    assert recovered.acquired is True
    assert recovered.completed_full_sweep is True


def test_concurrent_polling_workers_never_overlap(test_engine, db_session, frozen_monday_clock):
    events = [
        NDREventDTO(
            ndr_id=f"NDR-CP-{i:03d}",
            awb=f"DLV-CP-{i:03d}",
            brand="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="No answer",
            attempt_no=1,
            attempted_at=frozen_monday_clock.now(),
            payment_mode="COD",
            cod_amount=499,
            customer=CustomerDTO(name="U", phone=f"9811111{i:03d}", preferred_language="en"),
            address=AddressDTO(line1="1 Road", city="Pune", pincode="411021"),
            items=[ItemDTO(sku="S", name="Item", qty=1)],
        )
        for i in range(10)
    ]
    entered_poll = threading.Event()
    release_poll = threading.Event()

    class SlowMockTMS(MockTMSClient):
        def list_ndr_events(self, api_key: str, page: int = 1, page_size: int = 50):
            entered_poll.set()
            release_poll.wait(timeout=3.0)
            return super().list_ndr_events(api_key, page=page, page_size=page_size)

    mock_tms = SlowMockTMS(
        events=events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=frozen_monday_clock,
        sleep_fn=lambda _: None,
    )
    SessionFactory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    p1 = NdrPollingWorker(tms_service=tms_svc, clock=frozen_monday_clock)
    p2 = NdrPollingWorker(tms_service=tms_svc, clock=frozen_monday_clock)
    p1._ensure_checkpoint(db_session)

    def run_worker(worker):
        with SessionFactory() as s:
            return worker.run_once(s, api_key="k")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_worker, p1)
        assert entered_poll.wait(timeout=2.0)
        f2 = pool.submit(run_worker, p2)
        time.sleep(0.05)
        release_poll.set()
        r1, r2 = f1.result(), f2.result()

    acquired_flags = sorted([r1.acquired, r2.acquired])
    assert acquired_flags == [False, True]
    assert db_session.scalar(select(func.count(NdrEvent.id))) == 10


def test_reminder_worker_one_reminder_db_constraint_stop_and_takeover_suppression(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=frozen_monday_clock,
        sleep_fn=lambda _: None,
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    conv_svc = ConversationService(tms_svc, MockLLMProvider(), clock=frozen_monday_clock)
    worker = ReminderWorker(conv_svc, clock=frozen_monday_clock, silence_minutes=15)

    c_silent = conv_svc.start_conversation(db_session, "DLVTEST1001", "k")
    c_stop = conv_svc.start_conversation(db_session, "DLVTEST1002", "k")
    c_takeover = conv_svc.start_conversation(db_session, "DLVTEST1003", "k")

    # Apply STOP and human takeover before silence window elapses
    conv_svc.handle_customer_message(db_session, c_stop.conversation_id, "STOP", "k")
    conv_svc.takeover_conversation(db_session, c_takeover.conversation_id, "ops-1")

    # Advance 20 minutes -> only c_silent receives 1 reminder
    frozen_monday_clock.advance(minutes=20)
    res1 = worker.run_once(db_session)
    assert res1.reminders_sent == 1
    assert res1.handed_to_ops == 0

    # Advance another 20 minutes -> c_silent handed to ops; STOP & takeover untouched
    frozen_monday_clock.advance(minutes=20)
    res2 = worker.run_once(db_session)
    assert res2.reminders_sent == 0
    assert res2.handed_to_ops == 1

    silent_conv = db_session.get(Conversation, c_silent.conversation_id)
    assert silent_conv.reminder_count == 1
    assert silent_conv.state == ConversationState.HUMAN_REVIEW

    # DB-level check constraint rejects reminder_count > 1
    silent_conv.reminder_count = 2
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_reconciliation_worker_and_cost_retry_integrity(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    wrapper = _NoLookupAdapterWrapper(mock_tms)
    tms_svc = ReliableTMSService(
        adapter=wrapper,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        max_retries=2,
        base_backoff_seconds=0.01,
        clock=frozen_monday_clock,
        sleep_fn=lambda _: None,
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    conv_svc = ConversationService(tms_svc, MockLLMProvider(), clock=frozen_monday_clock)

    start = conv_svc.start_conversation(db_session, "DLVTEST1001", "k")
    conv_svc.handle_customer_message(
        db_session, start.conversation_id, "Deliver tomorrow morning", "k"
    )
    # Test lost write before commit -> stays AMBIGUOUS -> then TMS commits -> worker resolves!
    mock_tms.faults.lose_next_writes_before_commit = 1
    turn_amb = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "Yes, correct", "k"
    )
    assert turn_amb.state == ConversationState.HUMAN_REVIEW
    cost_after_turn = turn_amb.cost_inr

    # Worker runs while still unapplied on TMS -> stays AMBIGUOUS
    reconciler = ReconciliationWorker(tms_service=tms_svc, clock=frozen_monday_clock)
    w1 = reconciler.run_once(db_session, api_key="k")
    assert w1.checked == 1
    assert w1.verified == 0
    assert w1.still_ambiguous == 1

    # Now simulate delayed TMS commit with the same idempotency key
    op = db_session.scalar(select(TmsOperation).where(TmsOperation.awb == "DLVTEST1001"))
    from app.integrations.tms.base import ReattemptRequest

    mock_tms.schedule_reattempt(
        "k",
        ReattemptRequest(
            awb="DLVTEST1001",
            scheduled_date=date(2026, 12, 22),
            slot="morning",
        ),
        idempotency_key=op.idempotency_key,
    )
    w2 = reconciler.run_once(db_session, api_key="k")
    assert w2.checked == 1
    assert w2.verified == 1
    assert w2.still_ambiguous == 0

    db_session.refresh(op)
    assert op.status == TmsOperationStatus.VERIFIED
    conv = db_session.get(Conversation, start.conversation_id)
    assert conv.state == ConversationState.RESOLVED
    assert conv.cost_source == "mock"
    assert conv.cost_inr == cost_after_turn  # reconciliation did not double-charge message cost
    assert conv.cost_inr > Decimal("0.0000")
