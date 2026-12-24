
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.core.dependencies import build_runtime_container, get_runtime_container
from app.main import app
from app.models import ShipmentTimelineEvent
from app.models.enums import ShipmentStatus


def _configure_test_app(
    db_session,
    monkeypatch,
    enable_eval: bool,
    frozen_monday_clock,
    sample_ndr_events,
):
    from app.core import config as config_mod
    from app.core.database import get_db
    from app.integrations.tms import MockFaultConfig, MockTMSClient

    test_settings = Settings(
        app_env="test",
        enable_eval_api=enable_eval,
        ops_api_token="test-ops-secret-token",
        ops_auth_secret="test-fernet-signing-secret",
        tms_rate_limit_per_min=500,
    )
    monkeypatch.setattr(config_mod, "get_settings", lambda: test_settings)
    # Also patch module-level get_settings references inside routers
    from app.api import eval_routes, ops_routes

    monkeypatch.setattr(eval_routes, "get_settings", lambda: test_settings)
    monkeypatch.setattr(ops_routes, "get_settings", lambda: test_settings)

    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    container = build_runtime_container(
        settings=test_settings, clock=frozen_monday_clock, tms_adapter=mock_tms
    )

    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_runtime_container] = lambda: container
    return TestClient(app), container, mock_tms


def test_eval_api_disabled_by_default(
    db_session, monkeypatch, frozen_monday_clock, sample_ndr_events
):
    client, _, _ = _configure_test_app(
        db_session, monkeypatch, enable_eval=False,
        frozen_monday_clock=frozen_monday_clock, sample_ndr_events=sample_ndr_events,
    )
    try:
        r1 = client.post(
            "/api/eval/conversations",
            json={"awb": "DLVTEST1001", "tms_api_key": "secret-eval-key"},
        )
        assert r1.status_code == 404
        r2 = client.post(
            "/api/eval/conversations/00000000-0000-0000-0000-000000000000/messages",
            json={"text": "hello"},
        )
        assert r2.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_eval_api_exact_contracts_and_no_plaintext_key_storage(
    db_session, monkeypatch, frozen_monday_clock, sample_ndr_events, caplog
):
    client, container, mock_tms = _configure_test_app(
        db_session, monkeypatch, enable_eval=True,
        frozen_monday_clock=frozen_monday_clock, sample_ndr_events=sample_ndr_events,
    )
    secret_key = "eval-tms-key-plaintext-must-not-leak"
    try:
        start_resp = client.post(
            "/api/eval/conversations",
            json={"awb": "DLVTEST1001", "tms_api_key": secret_key},
        )
        assert start_resp.status_code == 200
        start_body = start_resp.json()
        assert set(start_body.keys()) == {"conversation_id", "messages"}
        assert isinstance(start_body["conversation_id"], str)
        assert len(start_body["messages"]) == 1
        assert set(start_body["messages"][0].keys()) == {"text"}

        conv_id = start_body["conversation_id"]
        m1 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Deliver tomorrow morning please"},
        )
        assert m1.status_code == 200
        assert set(m1.json().keys()) == {"messages"}
        assert set(m1.json()["messages"][0].keys()) == {"text"}

        m2 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Yes, correct"},
        )
        assert m2.status_code == 200
        assert set(m2.json().keys()) == {"messages"}
        # Synchronous completion: TMS write already verified before HTTP response returns!
        assert mock_tms.get_shipment(secret_key, "DLVTEST1001").status == "REATTEMPT_SCHEDULED"

        # Ensure secret_key never appears in logs or DB audit/timeline/messages
        assert secret_key not in caplog.text
        timeline = db_session.scalars(select(ShipmentTimelineEvent)).all()
        for ev in timeline:
            assert secret_key not in str(ev.metadata_json)
            assert secret_key not in ev.summary
    finally:
        app.dependency_overrides.clear()


def test_ops_api_auth_shipments_conversations_takeover_and_live_metrics(
    db_session, monkeypatch, frozen_monday_clock, sample_ndr_events
):
    client, container, mock_tms = _configure_test_app(
        db_session, monkeypatch, enable_eval=True,
        frozen_monday_clock=frozen_monday_clock, sample_ndr_events=sample_ndr_events,
    )
    auth_headers = {"Authorization": "Bearer test-ops-secret-token"}
    try:
        # Unauthorized requests must be rejected
        assert client.get("/api/ops/metrics").status_code == 401
        assert client.get("/api/ops/shipments").status_code == 401

        # Ingest & run 2 conversations (1 reattempt + confirmed delivery, 1 RTO)
        container.tms_service.ingest_all_ndr_events(db_session, "k")
        c1 = container.conversation_service.start_conversation(db_session, "DLVTEST1001", "k")
        container.conversation_service.handle_customer_message(
            db_session, c1.conversation_id, "Deliver tomorrow morning", "k"
        )
        container.conversation_service.handle_customer_message(
            db_session, c1.conversation_id, "Yes, correct", "k"
        )
        # Confirm actual courier delivery -> rescued_delivered_count = 1 (distinct from scheduled)
        deliver_resp = client.post(
            "/api/ops/shipments/DLVTEST1001/delivery-outcome",
            json={"delivered": True},
            headers=auth_headers,
        )
        assert deliver_resp.status_code == 200
        assert deliver_resp.json()["current_status"] == ShipmentStatus.DELIVERED_RESCUED.value

        # List & filter shipments; verify no raw phone numbers exposed
        ships_resp = client.get(
            "/api/ops/shipments?brand=Bewakoof&awb=DLVTEST1001", headers=auth_headers
        )
        assert ships_resp.status_code == 200
        ships_data = ships_resp.json()
        assert ships_data["total"] == 1
        assert ships_data["items"][0]["customer_phone_masked"] == "******3210"
        assert "9876543210" not in ships_resp.text

        # Takeover, manual reply, and release
        take_resp = client.post(
            f"/api/ops/conversations/{c1.conversation_id}/takeover",
            json={"operator_id": "fatima"},
            headers=auth_headers,
        )
        assert take_resp.status_code == 200
        assert take_resp.json()["human_takeover"] is True

        rep_resp = client.post(
            f"/api/ops/conversations/{c1.conversation_id}/reply",
            json={"operator_id": "fatima", "text": "Your courier will reach before noon."},
            headers=auth_headers,
        )
        assert rep_resp.status_code == 200
        assert rep_resp.json()["sender"] == "operator"

        rel_resp = client.post(
            f"/api/ops/conversations/{c1.conversation_id}/release",
            json={"operator_id": "fatima"},
            headers=auth_headers,
        )
        assert rel_resp.status_code == 200
        assert rel_resp.json()["human_takeover"] is False

        # Conversation detail & timeline integrity
        detail = client.get(f"/api/ops/conversations/{c1.conversation_id}", headers=auth_headers)
        assert detail.status_code == 200
        timeline_types = [e["event_type"] for e in detail.json()["timeline"]]
        assert "NDR_INGESTED" in timeline_types
        assert "TMS_OP_VERIFIED" in timeline_types
        assert "DELIVERY_CONFIRMED" in timeline_types
        assert "HUMAN_TAKEOVER" in timeline_types
        assert "OPERATOR_MESSAGE_SENT" in timeline_types

        # Live metrics & worker status
        metrics = client.get("/api/ops/metrics", headers=auth_headers)
        assert metrics.status_code == 200
        m = metrics.json()
        assert m["total_ndr_events"] == 3
        assert m["rescued_delivered_count"] == 1
        assert m["reattempt_scheduled_count"] == 0
        assert "mock" in m["cost_by_source"]

        w_status = client.get("/api/ops/workers/status", headers=auth_headers)
        assert w_status.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_ops_httponly_cookie_session_persists_without_bearer_header(
    db_session, monkeypatch, frozen_monday_clock, sample_ndr_events
):
    client, _, _ = _configure_test_app(
        db_session,
        monkeypatch,
        enable_eval=False,
        frozen_monday_clock=frozen_monday_clock,
        sample_ndr_events=sample_ndr_events,
    )
    try:
        # Unauthenticated session restore returns 401
        assert client.get("/api/ops/auth/session").status_code == 401

        # Wrong token rejected at login
        bad = client.post(
            "/api/ops/auth/session",
            json={"operator_id": "aryan.ops", "token": "wrong-token"},
        )
        assert bad.status_code == 401

        # Valid token sets HttpOnly signed session cookie
        login = client.post(
            "/api/ops/auth/session",
            json={"operator_id": "aryan.ops", "token": "test-ops-secret-token"},
        )
        assert login.status_code == 200
        assert login.json() == {"authenticated": True, "operator_id": "aryan.ops"}
        assert "ndr_ops_session" in client.cookies

        # Refresh check & ops route succeed via cookie without Bearer header
        restore = client.get("/api/ops/auth/session")
        assert restore.status_code == 200
        assert restore.json() == {"authenticated": True, "operator_id": "aryan.ops"}
        assert client.get("/api/ops/metrics").status_code == 200

        # Sign out clears cookie
        logout = client.delete("/api/ops/auth/session")
        assert logout.status_code == 200
        assert client.get("/api/ops/auth/session").status_code == 401
        assert client.get("/api/ops/metrics").status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_reviewer_demo_access_and_batch_sync_restriction(
    db_session, monkeypatch, frozen_monday_clock, sample_ndr_events
):
    from app.api import eval_routes, ops_routes
    from app.core import config as config_mod
    from app.core.database import get_db
    from app.integrations.tms import MockFaultConfig, MockTMSClient

    def build_client(enable_demo: bool, reviewer_token: str = ""):
        test_settings = Settings(
            app_env="test",
            enable_eval_api=False,
            ops_api_token="test-ops-secret-token",
            ops_auth_secret="test-fernet-signing-secret",
            enable_reviewer_demo=enable_demo,
            ops_reviewer_token=reviewer_token,
            reviewer_operator_id="reviewer.ops",
            tms_rate_limit_per_min=500,
        )
        monkeypatch.setattr(config_mod, "get_settings", lambda: test_settings)
        monkeypatch.setattr(eval_routes, "get_settings", lambda: test_settings)
        monkeypatch.setattr(ops_routes, "get_settings", lambda: test_settings)

        mock_tms = MockTMSClient(
            events=sample_ndr_events,
            fault_config=MockFaultConfig(rate_limit_per_min=500),
            clock=frozen_monday_clock,
        )
        container = build_runtime_container(
            settings=test_settings, clock=frozen_monday_clock, tms_adapter=mock_tms
        )
        app.dependency_overrides[get_db] = lambda: db_session
        app.dependency_overrides[get_runtime_container] = lambda: container
        return TestClient(app), container

    try:
        # 1. Disabled by default: config says enabled=False and POST /demo returns 404
        client_disabled, _ = build_client(enable_demo=False)
        cfg_off = client_disabled.get("/api/ops/auth/demo")
        assert cfg_off.status_code == 200
        assert cfg_off.json()["enabled"] is False
        assert client_disabled.post("/api/ops/auth/demo").status_code == 404

        # 2. Enabled with revocable reviewer passcode
        client, container = build_client(
            enable_demo=True, reviewer_token="dellivery-reviewer-2026"
        )
        container.tms_service.ingest_all_ndr_events(db_session, "k")
        c1 = container.conversation_service.start_conversation(db_session, "DLVTEST1001", "k")

        cfg_on = client.get("/api/ops/auth/demo")
        assert cfg_on.status_code == 200
        assert cfg_on.json()["enabled"] is True
        assert cfg_on.json()["operator_id"] == "reviewer.ops"
        assert cfg_on.json()["passcode_configured"] is True
        assert "dellivery-reviewer-2026" not in cfg_on.text

        # 1-click reviewer sign-in sets cookie with role="reviewer"
        demo_login = client.post("/api/ops/auth/demo")
        assert demo_login.status_code == 200
        assert demo_login.json() == {
            "authenticated": True,
            "operator_id": "reviewer.ops",
            "role": "reviewer",
        }
        assert client.get("/api/ops/metrics").status_code == 200

        # Reviewer CAN perform human takeover, reply, and release
        assert (
            client.post(
                f"/api/ops/conversations/{c1.conversation_id}/takeover",
                json={"operator_id": "reviewer.ops"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/ops/conversations/{c1.conversation_id}/reply",
                json={"operator_id": "reviewer.ops", "text": "Reviewer verified reply."},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/ops/conversations/{c1.conversation_id}/release",
                json={"operator_id": "reviewer.ops"},
            ).status_code
            == 200
        )

        # Reviewer IS BLOCKED (403) from batch LLM triggers via cookie
        w_blocked = client.post("/api/ops/workers/run-once")
        assert w_blocked.status_code == 403
        o_blocked = client.post("/api/ops/outreach/run", json={"dry_run": False})
        assert o_blocked.status_code == 403

        # Reviewer bearer token is also restricted to reviewer role
        reviewer_headers = {"Authorization": "Bearer dellivery-reviewer-2026"}
        assert client.post("/api/ops/workers/run-once", headers=reviewer_headers).status_code == 403
        assert (
            client.post(
                "/api/ops/outreach/run", json={"dry_run": True}, headers=reviewer_headers
            ).status_code
            == 403
        )

        # Manual login form using reviewer passcode returns reviewer role
        client.delete("/api/ops/auth/session")
        manual_rev = client.post(
            "/api/ops/auth/session",
            json={"operator_id": "judge.01", "token": "dellivery-reviewer-2026"},
        )
        assert manual_rev.status_code == 200
        assert manual_rev.json() == {
            "authenticated": True,
            "operator_id": "judge.01",
            "role": "reviewer",
        }
        assert client.post("/api/ops/workers/run-once").status_code == 403

        # Full OPS_API_TOKEN retains batch trigger access
        op_headers = {"Authorization": "Bearer test-ops-secret-token"}
        assert (
            client.post(
                "/api/ops/outreach/run", json={"dry_run": True}, headers=op_headers
            ).status_code
            == 200
        )
    finally:
        app.dependency_overrides.clear()
