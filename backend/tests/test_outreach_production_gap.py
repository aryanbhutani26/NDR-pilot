import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.core.clock import IST
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.dependencies import build_runtime_container, get_runtime_container
from app.integrations.llm import GeminiLLMProvider, MockLLMProvider
from app.integrations.messaging import (
    DatabaseOnlyWhatsAppProvider,
    MockMessagingFaultConfig,
    MockWhatsAppProvider,
)
from app.integrations.tms import MockFaultConfig, MockTMSClient
from app.integrations.tms.base import AddressDTO, CustomerDTO, ItemDTO, NDREventDTO
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.main import app
from app.models import (
    BrandConfig,
    Conversation,
    Message,
    NdrEvent,
    OutreachJob,
    Shipment,
)
from app.models.enums import ConversationState, OutreachJobStatus, ShipmentStatus
from app.services.batch_processor import run_chunked_with_rate_limit_reset
from app.services.brand_config import BrandConfigService
from app.services.conversation_service import ConversationService
from app.services.outreach_service import OutreachDispatcherService, OutreachEligibilityService
from app.services.tms_service import ReliableTMSService
from app.workers.ndr_poller import NdrPollingWorker
from app.workers.outreach_worker import OutreachWorker


def _make_event(
    ndr_id: str,
    awb: str,
    *,
    brand: str = "Bewakoof",
    phone: str = "9876543210",
    lang: str | None = "en",
    attempt_no: int = 1,
    minutes_offset: int = 0,
) -> NDREventDTO:
    return NDREventDTO(
        ndr_id=ndr_id,
        awb=awb,
        brand=brand,
        reason_code="CUSTOMER_NOT_REACHABLE",
        courier_remark="Phone switched off",
        attempt_no=attempt_no,
        attempted_at=datetime(2026, 12, 21, 9, 0, 0, tzinfo=IST)
        + timedelta(minutes=minutes_offset),
        payment_mode="COD",
        cod_amount=599,
        customer=CustomerDTO(name="Priya Sharma", phone=phone, preferred_language=lang),
        address=AddressDTO(line1="12 MG Road", city="Bengaluru", pincode="560038"),
        items=[ItemDTO(sku="SKU1", name="T-shirt", qty=1)],
    )


def _setup_stack(db_session, events, clock, messaging_provider=None):
    mock_tms = MockTMSClient(
        events=events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=clock,
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=clock,
        sleep_fn=lambda _: None,
    )
    msg_provider = messaging_provider or MockWhatsAppProvider(clock=clock)
    conv_svc = ConversationService(
        tms_svc,
        MockLLMProvider(),
        clock=clock,
        brand_service=BrandConfigService(),
        messaging_provider=msg_provider,
    )
    dispatcher = OutreachDispatcherService(
        conversation_service=conv_svc,
        messaging_provider=msg_provider,
        clock=clock,
        settings=Settings(
            outreach_batch_size=20,
            outreach_max_attempts=3,
            outreach_base_backoff_seconds=1.0,
            outreach_lease_seconds=120,
        ),
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        sleep_fn=lambda _: None,
    )
    return mock_tms, tms_svc, conv_svc, msg_provider, dispatcher


def test_concurrent_start_conversation_creates_single_conversation(
    test_engine, db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms, tms_svc, _, msg_provider, _ = _setup_stack(
        db_session, sample_ndr_events, frozen_monday_clock
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    db_session.commit()

    SessionFactory = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    def _worker_call():
        with SessionFactory() as local_db:
            svc = ConversationService(
                tms_svc,
                MockLLMProvider(),
                clock=frozen_monday_clock,
                messaging_provider=msg_provider,
            )
            return svc.start_conversation(local_db, "DLVTEST1001", "k")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [f.result() for f in [pool.submit(_worker_call) for _ in range(4)]]

    assert db_session.scalar(select(func.count(Conversation.id))) == 1
    assert db_session.scalar(select(func.count(Message.id))) == 1
    conv_ids = {r.conversation_id for r in results}
    assert len(conv_ids) == 1
    assert sum(1 for r in results if not r.already_existed) == 1
    assert sum(1 for r in results if r.already_existed) == 3

    # Repeated sequential call also returns existing result without overwriting state
    conv = db_session.scalar(select(Conversation))
    assert conv is not None
    conv.state = ConversationState.COLLECTING_INFO
    db_session.commit()

    again = _worker_call()
    assert again.already_existed is True
    assert again.conversation_id == conv.id
    db_session.refresh(conv)
    assert conv.state == ConversationState.COLLECTING_INFO
    assert db_session.scalar(select(func.count(Message.id))) == 1


def test_duplicate_ndr_ingestion_and_duplicate_outreach_jobs_prevented(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms, tms_svc, _, _, dispatcher = _setup_stack(
        db_session, sample_ndr_events, frozen_monday_clock
    )
    poller = NdrPollingWorker(
        tms_service=tms_svc,
        clock=frozen_monday_clock,
        outreach_dispatcher=dispatcher,
    )
    first = poller.run_once(db_session, api_key="k")
    assert first.events_created == 3
    assert db_session.scalar(select(func.count(OutreachJob.id))) == 3

    # Re-polling the same pages creates 0 duplicate NDR events and 0 duplicate jobs
    second = poller.run_once(db_session, api_key="k")
    assert second.events_created == 0
    assert db_session.scalar(select(func.count(NdrEvent.id))) == 3
    assert db_session.scalar(select(func.count(OutreachJob.id))) == 3

    # Explicit scan also reports already_queued cleanly
    rescan = dispatcher.scan_and_enqueue(db_session, dry_run=False)
    assert rescan.jobs_created == 0
    assert rescan.already_queued == 3


def test_worker_crash_lease_recovery_reconciles_without_duplicate_send(
    db_session, frozen_monday_clock
):
    events = [_make_event("NDR-CRASH-1", "DLV-CRASH-1", phone="9911002233")]
    provider = MockWhatsAppProvider(clock=frozen_monday_clock)
    _, tms_svc, _, _, dispatcher = _setup_stack(
        db_session, events, frozen_monday_clock, messaging_provider=provider
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    dispatcher.scan_and_enqueue(db_session, dry_run=False)

    job = db_session.scalar(select(OutreachJob))
    assert job is not None
    # Simulate worker 1 having called provider successfully and crashed BEFORE updating DB
    from app.integrations.messaging import WhatsAppSendRequest

    provider.send_message(
        WhatsAppSendRequest(
            awb=job.awb,
            recipient_phone="9911002233",
            recipient_phone_hash="hash1",
            message_text="hi",
            language="en",
            client_correlation_id=job.idempotency_key,
        )
    )
    assert len(provider.dispatch_calls) == 1

    job.status = OutreachJobStatus.IN_FLIGHT
    job.attempt_count = 1
    job.locked_by = "crashed-worker"
    job.lock_expires_at = frozen_monday_clock.now() - timedelta(minutes=5)
    db_session.commit()

    # Worker 2 wakes up after lease expiry -> reconciles via lookup without calling send_message!
    res = OutreachWorker(dispatcher=dispatcher, clock=frozen_monday_clock).run_once(
        db_session, batch_size=20, api_key="k"
    )
    assert res.dispatch.reconciled_checked == 1
    assert res.dispatch.reconciled_resolved == 1
    assert len(provider.dispatch_calls) == 1
    db_session.refresh(job)
    assert job.status == OutreachJobStatus.PROVIDER_ACCEPTED
    assert db_session.scalar(select(func.count(Conversation.id))) == 1


def test_provider_timeout_ambiguous_permanent_and_transient_retries(
    db_session, frozen_monday_clock
):
    events = [
        _make_event("NDR-AMB-1", "DLV-AMB-1", phone="9900112201"),
        _make_event("NDR-PERM-1", "DLV-PERM-1", phone="9900112202"),
        _make_event("NDR-TRN-1", "DLV-TRN-1", phone="9900112203"),
    ]
    provider = MockWhatsAppProvider(
        clock=frozen_monday_clock,
        faults=MockMessagingFaultConfig(
            timeout_after_accept_awbs={"DLV-AMB-1"},
            permanent_failure_awbs={"DLV-PERM-1"},
            transient_failures_before_success=1,
            transient_failure_awbs={"DLV-TRN-1"},
        ),
    )
    _, tms_svc, _, _, dispatcher = _setup_stack(
        db_session, events, frozen_monday_clock, messaging_provider=provider
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    worker = OutreachWorker(dispatcher=dispatcher, clock=frozen_monday_clock)

    run1 = worker.run_once(db_session, batch_size=20, api_key="k")
    assert run1.dispatch.ambiguous_count == 1
    assert run1.dispatch.provider_failures == 1
    assert run1.dispatch.retry_scheduled_count == 1

    amb_job = db_session.scalar(select(OutreachJob).where(OutreachJob.awb == "DLV-AMB-1"))
    perm_job = db_session.scalar(select(OutreachJob).where(OutreachJob.awb == "DLV-PERM-1"))
    trn_job = db_session.scalar(select(OutreachJob).where(OutreachJob.awb == "DLV-TRN-1"))
    assert amb_job is not None and amb_job.status == OutreachJobStatus.AMBIGUOUS
    assert perm_job is not None and perm_job.status == OutreachJobStatus.FAILED_PERMANENT
    assert trn_job is not None and trn_job.status == OutreachJobStatus.PENDING
    assert trn_job.next_attempt_at is not None

    # Advance clock past retry backoff -> reconciles ambiguous + succeeds transient retry
    # Permanent failure is NEVER retried!
    frozen_monday_clock.advance(seconds=10)
    run2 = worker.run_once(db_session, batch_size=20, api_key="k")
    assert run2.dispatch.reconciled_resolved == 1
    assert run2.dispatch.provider_accepted_count == 1

    db_session.refresh(amb_job)
    db_session.refresh(perm_job)
    db_session.refresh(trn_job)
    assert amb_job.status == OutreachJobStatus.PROVIDER_ACCEPTED
    assert perm_job.status == OutreachJobStatus.FAILED_PERMANENT
    assert perm_job.attempt_count == 1
    assert trn_job.status == OutreachJobStatus.PROVIDER_ACCEPTED
    # DLV-AMB-1 was never resent after timeout!
    amb_corrs = [c for c in provider.dispatch_calls if "DLV-AMB-1" in c]
    assert len(amb_corrs) == 1


def test_stop_takeover_and_global_opt_out_suppression(
    db_session, frozen_monday_clock
):
    events = [
        _make_event("NDR-STOP-1", "DLV-STOP-1", phone="9811111111"),
        _make_event("NDR-STOP-2", "DLV-STOP-2", phone="9811111111"),  # Same customer phone!
        _make_event("NDR-TAKE-1", "DLV-TAKE-1", phone="9822222222"),
    ]
    provider = MockWhatsAppProvider(clock=frozen_monday_clock)
    _, tms_svc, conv_svc, _, dispatcher = _setup_stack(
        db_session, events, frozen_monday_clock, messaging_provider=provider
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")

    # Queue STOP-1 and TAKE-1, start STOP-1 conversation and trigger STOP
    c_stop = conv_svc.start_conversation(db_session, "DLV-STOP-1", "k")
    stop_out = conv_svc.handle_customer_message(
        db_session, c_stop.conversation_id, "STOP", "k"
    )
    assert stop_out.state == ConversationState.OPTED_OUT

    # Sibling shipment DLV-STOP-2 shares customer_phone_hash -> MUST be suppressed globally!
    ship2 = db_session.scalar(select(Shipment).where(Shipment.awb == "DLV-STOP-2"))
    ndr2 = db_session.scalar(select(NdrEvent).where(NdrEvent.awb == "DLV-STOP-2"))
    assert ship2 is not None and ndr2 is not None
    elig = OutreachEligibilityService().evaluate_candidate(db_session, ndr2, ship2)
    assert elig.eligible is False
    assert elig.skip_reason == "CUSTOMER_GLOBAL_OPTED_OUT"

    # Enqueue DLV-TAKE-1, then insert human takeover BEFORE worker dispatch
    dispatcher.scan_and_enqueue(db_session, dry_run=False)
    job_take = db_session.scalar(select(OutreachJob).where(OutreachJob.awb == "DLV-TAKE-1"))
    assert job_take is not None
    ship_take = db_session.get(Shipment, job_take.shipment_id)
    assert ship_take is not None
    ship_take.current_status = ShipmentStatus.HUMAN_REVIEW
    db_session.commit()

    # Also test STOP applied right before send on a queued job (simulate race)
    ev4 = _make_event("NDR-STOP-RACE", "DLV-STOP-RACE", phone="9833333333")
    tms_svc._persist_ndr_event(db_session, ev4)
    db_session.commit()
    dispatcher.scan_and_enqueue(db_session, dry_run=False)
    ship_race = db_session.scalar(select(Shipment).where(Shipment.awb == "DLV-STOP-RACE"))
    assert ship_race is not None
    ship_race.opted_out = True
    db_session.commit()

    res = dispatcher.dispatch_pending_jobs(db_session, batch_size=20, api_key="k")
    assert res.dispatched_count == 0
    assert res.skipped_count == 2
    assert provider.dispatch_calls == []


def test_stale_superseded_ndr_multiple_events_and_dry_run(
    db_session, frozen_monday_clock
):
    events = [
        _make_event("NDR-OLD-1", "DLV-MULTI-1", phone="9844444441", attempt_no=1, minutes_offset=0),
        _make_event(
            "NDR-NEW-2", "DLV-MULTI-1", phone="9844444441", attempt_no=2, minutes_offset=30
        ),
        _make_event("NDR-INACT-1", "DLV-INACT-1", brand="Wakefit", phone="9844444442"),
    ]
    provider = MockWhatsAppProvider(clock=frozen_monday_clock)
    _, tms_svc, _, _, dispatcher = _setup_stack(
        db_session, events, frozen_monday_clock, messaging_provider=provider
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    db_session.add(BrandConfig(name="Wakefit", active=False))
    db_session.commit()

    # Dry-run creates zero jobs, zero conversations, zero messages, and spots stale & inactive
    dry = OutreachWorker(dispatcher=dispatcher, clock=frozen_monday_clock).run_once(
        db_session, batch_size=20, dry_run=True, api_key="k"
    )
    assert dry.scan.candidates_found == 3
    assert dry.scan.eligible_candidates == 1
    assert dry.scan.stale_superseded_events == 1
    assert dry.scan.skipped_by_reason["SUPERSEDED_BY_NEWER_NDR"] == 1
    assert dry.scan.skipped_by_reason["BRAND_INACTIVE"] == 1
    assert db_session.scalar(select(func.count(OutreachJob.id))) == 0
    assert db_session.scalar(select(func.count(Conversation.id))) == 0
    assert db_session.scalar(select(func.count(Message.id))) == 0
    assert provider.dispatch_calls == []


def test_real_provider_acceptance_vs_delivery_status_and_db_only_separation(
    db_session, sample_ndr_events, frozen_monday_clock
):
    # 1. DB-only provider must NOT report WhatsApp acceptance or delivery
    _, tms_svc, _, _, db_only_disp = _setup_stack(
        db_session,
        sample_ndr_events[:1],
        frozen_monday_clock,
        messaging_provider=DatabaseOnlyWhatsAppProvider(),
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")
    w_db = OutreachWorker(dispatcher=db_only_disp, clock=frozen_monday_clock).run_once(
        db_session, batch_size=20, api_key="k"
    )
    assert w_db.dispatch.db_only_count == 1
    assert w_db.dispatch.provider_accepted_count == 0
    assert w_db.dispatch.delivered_count == 0

    # 2. Mock WhatsApp BSP accepts initially (ACCEPTED != DELIVERED)
    ev2 = _make_event("NDR-BSP-1", "DLV-BSP-1", phone="9855555555")
    bsp = MockWhatsAppProvider(clock=frozen_monday_clock)
    _, _, conv_svc2, _, bsp_disp = _setup_stack(
        db_session, [ev2], frozen_monday_clock, messaging_provider=bsp
    )
    tms_svc._persist_ndr_event(db_session, ev2)
    db_session.commit()
    w_bsp = OutreachWorker(dispatcher=bsp_disp, clock=frozen_monday_clock).run_once(
        db_session, batch_size=20, api_key="k"
    )
    assert w_bsp.dispatch.provider_accepted_count == 1
    assert w_bsp.dispatch.delivered_count == 0

    job_bsp = db_session.scalar(select(OutreachJob).where(OutreachJob.awb == "DLV-BSP-1"))
    assert job_bsp is not None and job_bsp.provider_message_id is not None
    assert job_bsp.status == OutreachJobStatus.PROVIDER_ACCEPTED

    # 3. Delivery receipt transitions ACCEPTED -> DELIVERED
    receipt = bsp.simulate_delivery_receipt(job_bsp.provider_message_id, delivered=True)
    assert bsp_disp.apply_delivery_receipt(db_session, receipt) is True
    db_session.refresh(job_bsp)
    assert job_bsp.status == OutreachJobStatus.DELIVERED
    assert job_bsp.delivered_at is not None


def test_controlled_ops_outreach_api_metrics_and_no_pii_leakage(
    db_session, monkeypatch, frozen_monday_clock, sample_ndr_events, caplog
):
    monkeypatch.setenv("OPS_API_TOKEN", "ops-secret-token-for-outreach")
    monkeypatch.setenv("ENABLE_EVAL_API", "false")
    from app.core.config import get_settings

    get_settings.cache_clear()
    cfg = get_settings()
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    bsp = MockWhatsAppProvider(clock=frozen_monday_clock)
    container = build_runtime_container(
        settings=cfg, clock=frozen_monday_clock, tms_adapter=mock_tms, messaging_provider=bsp
    )
    container.tms_service.ingest_all_ndr_events(db_session, "k")

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_runtime_container] = lambda: container
    client = TestClient(app)
    headers = {"Authorization": "Bearer ops-secret-token-for-outreach"}
    caplog.set_level(logging.INFO)
    try:
        assert client.post("/api/ops/outreach/run", json={"dry_run": True}).status_code == 401
        assert (
            client.post(
                "/api/ops/outreach/run",
                json={"dry_run": True, "eligible_only": False},
                headers=headers,
            ).status_code
            == 400
        )

        dry = client.post(
            "/api/ops/outreach/run",
            json={"dry_run": True, "batch_size": 20, "brand": "Bewakoof"},
            headers=headers,
        )
        assert dry.status_code == 200
        assert dry.json()["eligible_candidates"] == 1
        assert dry.json()["jobs_created"] == 0

        # Real guarded dispatch for brand Bewakoof
        live = client.post(
            "/api/ops/outreach/run",
            json={"dry_run": False, "batch_size": 20, "brand": "Bewakoof"},
            headers=headers,
        )
        assert live.status_code == 200
        assert live.json()["provider_accepted_count"] == 1
        assert live.json()["delivered_count"] == 0

        # Metrics separate ingested vs eligible vs accepted vs delivered
        metrics = client.get("/api/ops/metrics", headers=headers).json()
        assert metrics["ndrs_ingested_count"] == 3
        assert metrics["eligible_for_outreach_count"] == 2
        assert metrics["outreach_attempted_count"] == 1
        assert metrics["whatsapp_accepted_count"] == 1
        assert metrics["whatsapp_delivered_count"] == 0

        jobs_resp = client.get("/api/ops/outreach/jobs", headers=headers)
        assert jobs_resp.status_code == 200
        assert len(jobs_resp.json()) == 1

        # Verify no customer PII (raw phones, names, addresses) leaks in responses or logs
        combined_text = dry.text + live.text + jobs_resp.text + caplog.text
        for pii in ("9876543210", "9123456789", "9988776655", "Test User", "12 MG Road"):
            assert pii not in combined_text
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


def test_gemini_rate_limit_wait_and_batch_of_20_execution():
    # 1. GeminiLLMProvider waits for reset on 429 RESOURCE_EXHAUSTED and succeeds
    sleeps: list[float] = []
    calls = {"n": 0}

    def _fake_generate_content(**kwargs):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("429 RESOURCE_EXHAUSTED retry in 12.5s")
        return SimpleNamespace(
            text=json.dumps(
                {
                    "language": "en",
                    "intent": "reattempt",
                    "day_offset": 1,
                    "requested_date": None,
                    "slot": "morning",
                    "line1": None,
                    "landmark": None,
                    "pincode": None,
                    "reason_summary": "tomorrow morning",
                }
            ),
            usage_metadata=SimpleNamespace(prompt_token_count=20, candidates_token_count=10),
        )

    provider = GeminiLLMProvider(
        api_key="test-gemini-key",
        sleep_fn=sleeps.append,
        rate_limit_wait_seconds=60.0,
        rate_limit_max_retries=3,
    )
    provider._client = SimpleNamespace(
        models=SimpleNamespace(generate_content=_fake_generate_content)
    )
    extracted = provider.extract_turn(
        "Deliver tomorrow morning", "CUSTOMER_NOT_REACHABLE", "CONTACTED", "en"
    )
    assert extracted.intent == "reattempt"
    assert calls["n"] == 3
    assert sleeps == [12.5, 12.5]
    assert provider.rate_limit_waits == 2

    # 2. ChunkedBatchRunner processes 100 items in batches of 20, waits for reset on 429,
    # and finishes each batch of 20 before advancing to the next 20.
    batch_sleeps: list[float] = []
    order: list[int] = []
    throttled_once = {25, 65}

    def _process(idx: int) -> int:
        if idx in throttled_once:
            throttled_once.remove(idx)
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota limit reached")
        order.append(idx)
        return idx

    summary = run_chunked_with_rate_limit_reset(
        list(range(100)),
        _process,
        batch_size=20,
        rate_limit_reset_seconds=60.0,
        sleep_fn=batch_sleeps.append,
    )
    assert summary.total_items == 100
    assert summary.batch_size == 20
    assert summary.batches_processed == 5
    assert summary.succeeded == 100
    assert summary.failed == 0
    assert len(batch_sleeps) >= 2
    # Every item in batch 0..19 completed before item 20 started
    assert max(order.index(i) for i in range(20)) < min(order.index(i) for i in range(20, 40))
    # Every item in batch 20..39 completed before item 40 started
    assert max(order.index(i) for i in range(20, 40)) < min(
        order.index(i) for i in range(40, 60)
    )


def test_db_only_cost_separation_and_reminder_suppression(
    db_session, monkeypatch, sample_ndr_events, frozen_monday_clock
):
    from app.workers.reminder_worker import ReminderWorker

    monkeypatch.setenv("OPS_API_TOKEN", "ops-cost-test-token")
    monkeypatch.setenv("MESSAGING_MODE", "db_only")
    monkeypatch.setenv("BILL_DB_ONLY_MESSAGING", "false")
    monkeypatch.setenv("REMINDER_SKIP_DB_ONLY", "true")
    get_settings.cache_clear()
    cfg = get_settings()

    # Run 2 DB-only outreach jobs + 1 BSP-accepted job + 1 delivered rescue
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    container_db = build_runtime_container(
        settings=cfg,
        clock=frozen_monday_clock,
        tms_adapter=mock_tms,
        messaging_provider=DatabaseOnlyWhatsAppProvider(),
    )
    container_db.tms_service.ingest_all_ndr_events(db_session, "k")

    # Dispatch all 3 under db_only
    w_db = OutreachWorker(dispatcher=container_db.outreach_dispatcher, clock=frozen_monday_clock)
    w_db.run_once(db_session, batch_size=3, api_key="k")

    # Advance 20 minutes: ReminderWorker(skip_db_only=True) MUST NOT bill or escalate DB_ONLY rows
    frozen_monday_clock.advance(minutes=20)
    rem_res = ReminderWorker(
        conversation_service=container_db.conversation_service,
        clock=frozen_monday_clock,
        skip_db_only=True,
    ).run_once(db_session)
    assert rem_res.evaluated == 0
    assert rem_res.reminders_sent == 0

    # Simulate 1 responded & delivered rescue on DLVTEST1001
    c1 = db_session.scalar(select(Conversation).where(Conversation.awb == "DLVTEST1001"))
    assert c1 is not None
    container_db.conversation_service.handle_customer_message(
        db_session, c1.id, "Deliver tomorrow morning", "k"
    )
    container_db.conversation_service.handle_customer_message(
        db_session, c1.id, "Yes, correct", "k"
    )
    container_db.tms_service.confirm_delivery_outcome(db_session, "DLVTEST1001", delivered=True)

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_runtime_container] = lambda: container_db
    client = TestClient(app)
    headers = {"Authorization": "Bearer ops-cost-test-token"}
    try:
        m = client.get("/api/ops/metrics", headers=headers).json()
        # DB_ONLY template rows must NOT inflate total_cost_inr or cost_per_rescued_inr!
        assert float(m["simulated_db_only_cost_inr"]) > 0.0
        assert float(m["verified_messaging_cost_inr"]) == 0.0
        assert float(m["total_cost_inr"]) == float(m["llm_cost_inr"])
        assert float(m["cost_per_rescued_inr"]) < 10.0
        assert m["cost_threshold_exceeded"] is False
        assert m["human_review_count"] == 0
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
