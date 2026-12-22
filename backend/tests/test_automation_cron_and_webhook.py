from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.database import get_db
from app.core.dependencies import build_runtime_container, get_runtime_container
from app.integrations.messaging import MockWhatsAppProvider
from app.integrations.tms import MockFaultConfig, MockTMSClient
from app.main import app
from app.models import Conversation, NdrEvent, OutreachJob


def _setup_client(db_session, monkeypatch, events, clock, *, cron_secret, webhook_secret=""):
    monkeypatch.setenv("OPS_API_TOKEN", "ops-cron-test-token")
    monkeypatch.setenv("CRON_SECRET", cron_secret)
    monkeypatch.setenv("TMS_WEBHOOK_SECRET", webhook_secret)
    monkeypatch.setenv("AUTO_ENQUEUE_OUTREACH_ON_POLL", "true")
    monkeypatch.setenv("OUTREACH_BATCH_SIZE", "20")
    get_settings.cache_clear()
    cfg = get_settings()

    mock_tms = MockTMSClient(
        events=events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=clock,
    )
    bsp = MockWhatsAppProvider(clock=clock)
    container = build_runtime_container(
        settings=cfg, clock=clock, tms_adapter=mock_tms, messaging_provider=bsp
    )

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_runtime_container] = lambda: container
    app.dependency_overrides[get_settings] = lambda: cfg
    return TestClient(app), bsp, mock_tms


def test_cron_worker_cycle_auto_ingests_and_initiates_conversations(
    db_session, monkeypatch, sample_ndr_events, frozen_monday_clock
):
    client, bsp, _ = _setup_client(
        db_session,
        monkeypatch,
        sample_ndr_events,
        frozen_monday_clock,
        cron_secret="cron-super-secret-value-1234",
    )
    try:
        # Missing or wrong secret MUST return 401
        assert client.post("/api/cron/worker-cycle").status_code == 401
        assert (
            client.post(
                "/api/cron/worker-cycle",
                headers={"Authorization": "Bearer wrong-secret"},
            ).status_code
            == 401
        )

        # Valid CRON_SECRET triggers poll -> enqueue -> outreach dispatch
        resp = client.post(
            "/api/cron/worker-cycle",
            headers={"Authorization": "Bearer cron-super-secret-value-1234"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["poller"]["events_created"] == 3
        assert body["outreach"]["dispatched_count"] == 3
        assert body["outreach"]["provider_accepted_count"] == 3
        assert db_session.scalar(select(func.count(NdrEvent.id))) == 3
        assert db_session.scalar(select(func.count(Conversation.id))) == 3
        assert db_session.scalar(select(func.count(OutreachJob.id))) == 3
        assert len(bsp.dispatch_calls) == 3

        # Subsequent cron invocation is idempotent (0 duplicates)
        again = client.post(
            "/api/cron/worker-cycle",
            headers={"Authorization": "Bearer cron-super-secret-value-1234"},
        )
        assert again.status_code == 200
        assert again.json()["poller"]["events_created"] == 0
        assert again.json()["outreach"]["jobs_created"] == 0
        assert again.json()["outreach"]["dispatched_count"] == 0
        assert len(bsp.dispatch_calls) == 3
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


def test_tms_webhook_verifies_authoritative_tms_and_initiates_outreach(
    db_session, monkeypatch, sample_ndr_events, frozen_monday_clock
):
    client, bsp, _ = _setup_client(
        db_session,
        monkeypatch,
        sample_ndr_events,
        frozen_monday_clock,
        cron_secret="cron-super-secret-value-1234",
        webhook_secret="wh-secret-9999",
    )
    try:
        # Reject unauthenticated webhook when TMS_WEBHOOK_SECRET is configured
        assert (
            client.post("/api/webhooks/tms", json={"event": "ndr.created", "awb": "DLVTEST1001"})
            .status_code
            == 401
        )

        # Reject spoofed AWB not present on TMS
        missing = client.post(
            "/api/webhooks/tms",
            headers={"X-Webhook-Secret": "wh-secret-9999"},
            json={"event": "ndr.created", "awb": "SPOOF9999"},
        )
        assert missing.status_code == 404
        assert db_session.scalar(select(func.count(Conversation.id))) == 0

        # Valid AWB corroborated from TMS -> ingests + auto-initiates conversation
        ok = client.post(
            "/api/webhooks/tms",
            headers={"X-Webhook-Secret": "wh-secret-9999"},
            json={"event": "ndr.created", "data": {"awb": "DLVTEST1001"}},
        )
        assert ok.status_code == 200
        data = ok.json()
        assert data["verified_from_tms"] is True
        assert data["event_created"] is True
        assert data["jobs_created"] == 1
        assert data["dispatched_count"] == 1
        assert len(bsp.dispatch_calls) == 1
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


def test_ops_manual_worker_run_once_requires_auth_and_runs_cycle(
    db_session, monkeypatch, sample_ndr_events, frozen_monday_clock
):
    client, _, _ = _setup_client(
        db_session,
        monkeypatch,
        sample_ndr_events,
        frozen_monday_clock,
        cron_secret="cron-super-secret-value-1234",
    )
    try:
        assert client.post("/api/ops/workers/run-once").status_code == 401
        r = client.post(
            "/api/ops/workers/run-once",
            headers={"Authorization": "Bearer ops-cron-test-token"},
        )
        assert r.status_code == 200
        assert r.json()["poller"]["events_created"] == 3
        assert r.json()["outreach"]["dispatched_count"] == 3
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
