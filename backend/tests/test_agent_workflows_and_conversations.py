from datetime import date, datetime

import pytest
from sqlalchemy import select

from app.core.clock import IST, FrozenClock
from app.integrations.llm import MockLLMProvider
from app.integrations.tms import MockFaultConfig, MockTMSClient, TMSAdapter
from app.integrations.tms.base import AddressDTO, CustomerDTO, ItemDTO, NDREventDTO
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.models import AuditLog, Conversation, NdrEvent, ShipmentTimelineEvent
from app.models.enums import ConversationState
from app.services.conversation_service import ConversationService
from app.services.tms_service import ReliableTMSService


def _setup_services(db_session, events, clock, fault_config=None, hide_lookup=False):
    mock_tms = MockTMSClient(
        events=events,
        fault_config=fault_config or MockFaultConfig(rate_limit_per_min=500),
        clock=clock,
    )
    adapter: TMSAdapter = mock_tms
    if hide_lookup:
        from tests.test_tms_reliability_edge_cases import _NoLookupAdapterWrapper

        adapter = _NoLookupAdapterWrapper(mock_tms)

    tms_svc = ReliableTMSService(
        adapter=adapter,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        max_retries=2,
        base_backoff_seconds=0.01,
        clock=clock,
        sleep_fn=lambda _: None,
    )
    tms_svc.ingest_all_ndr_events(db_session, api_key="test-key")
    conv_svc = ConversationService(
        tms_service=tms_svc,
        llm_provider=MockLLMProvider(),
        clock=clock,
    )
    return mock_tms, tms_svc, conv_svc


def test_reattempt_multiturn_sunday_rejection_and_confirmation_gate(
    db_session, sample_ndr_events
):
    # Friday 2026-12-18 -> +2 days is Sunday 2026-12-20
    friday_clock = FrozenClock(datetime(2026, 12, 18, 9, 20, 0, tzinfo=IST))
    events = [
        NDREventDTO(
            ndr_id="NDR-SUN-1",
            awb="DLV-SUN-1",
            brand="Bewakoof",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="Phone switched off",
            attempt_no=1,
            attempted_at=datetime(2026, 12, 18, 9, 0, 0, tzinfo=IST),
            payment_mode="COD",
            cod_amount=599,
            customer=CustomerDTO(name="Test", phone="9876543210", preferred_language="hinglish"),
            address=AddressDTO(line1="12 MG Road", city="Mumbai", pincode="400021"),
            items=[ItemDTO(sku="S1", name="Tee", qty=1)],
        )
    ]
    mock_tms, _, conv_svc = _setup_services(db_session, events, friday_clock)

    start = conv_svc.start_conversation(db_session, "DLV-SUN-1", "test-key")
    assert start.state == ConversationState.CONTACTED
    assert start.language == "hinglish"

    # SLA check: 20 minutes after attempted_at <= 30 min -> not breached
    ndr_ev = db_session.scalar(select(NdrEvent).where(NdrEvent.ndr_id == "NDR-SUN-1"))
    assert ndr_ev.sla_breached is False

    # Turn 1: customer asks for Sunday ("parso subah" on Friday = Sunday)
    t1 = conv_svc.handle_customer_message(
        db_session,
        start.conversation_id,
        "Main ghar pe nahi tha, parso subah theek hai",
        "test-key",
    )
    assert t1.state == ConversationState.COLLECTING_INFO
    assert "Sunday" in t1.messages[0]
    # Slot "morning" should be preserved in context!
    conv = db_session.get(Conversation, start.conversation_id)
    assert conv.collected_entities.get("slot") == "morning"

    # Turn 2: customer picks tomorrow ("kal") without repeating slot -> agent remembers slot!
    t2 = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "kal bhej do", "test-key"
    )
    assert t2.state == ConversationState.AWAITING_CONFIRMATION
    assert mock_tms.get_shipment("test-key", "DLV-SUN-1").status == "NDR_OPEN"

    # Turn 3: customer rejects confirmation -> no TMS write, returns to COLLECTING_INFO
    t3 = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "nahi, badlo", "test-key"
    )
    assert t3.state == ConversationState.COLLECTING_INFO
    assert mock_tms.get_shipment("test-key", "DLV-SUN-1").status == "NDR_OPEN"

    # Turn 4: customer provides tomorrow evening
    t4 = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "kal shaam ko bhej do", "test-key"
    )
    assert t4.state == ConversationState.AWAITING_CONFIRMATION

    # Turn 5: customer confirms -> verified TMS write!
    t5 = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "Haan sahi hai", "test-key"
    )
    assert t5.state == ConversationState.RESOLVED
    assert t5.tms_verified is True
    assert t5.action_executed == "reattempt"
    remote = mock_tms.get_shipment("test-key", "DLV-SUN-1")
    assert remote.status == "REATTEMPT_SCHEDULED"
    assert remote.reattempt_date == date(2026, 12, 19)
    assert remote.reattempt_slot == "evening"


def test_address_issue_invalid_pincode_rejection_and_incremental_collection(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms, _, conv_svc = _setup_services(db_session, sample_ndr_events, frozen_monday_clock)
    start = conv_svc.start_conversation(db_session, "DLVTEST1002", "test-key")

    # Turn 1: partial address with invalid 5-digit pincode
    t1 = conv_svc.handle_customer_message(
        db_session,
        start.conversation_id,
        "Address galat hai. B-17, Green Park Extension, SBI ATM ke paas, pincode 11001",
        "test-key",
    )
    assert t1.state == ConversationState.COLLECTING_INFO
    assert "11001" in t1.messages[0]
    conv = db_session.get(Conversation, start.conversation_id)
    assert conv.collected_entities["line1"] == "B-17, Green Park Extension"
    assert conv.collected_entities["landmark"] == "SBI ATM"

    # Turn 2: customer supplies valid 6-digit pincode -> enters AWAITING_CONFIRMATION
    t2 = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "Sorry, 110016 hai", "test-key"
    )
    assert t2.state == ConversationState.AWAITING_CONFIRMATION

    # Turn 3: confirm -> TMS address updated
    t3 = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "Haan sahi hai", "test-key"
    )
    assert t3.state == ConversationState.RESOLVED
    assert t3.tms_verified is True
    remote = mock_tms.get_shipment("test-key", "DLVTEST1002")
    assert remote.status == "ADDRESS_UPDATED"
    assert remote.address.pincode == "110016"
    assert remote.address.landmark == "SBI ATM"


def test_cod_prepaid_and_customer_refused_rto_in_tamil_and_hindi(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms, _, conv_svc = _setup_services(db_session, sample_ndr_events, frozen_monday_clock)

    # Tamil COD -> prepaid
    start_ta = conv_svc.start_conversation(db_session, "DLVTEST1003", "test-key")
    t1 = conv_svc.handle_customer_message(
        db_session, start_ta.conversation_id, "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?", "test-key"
    )
    assert t1.state == ConversationState.AWAITING_CONFIRMATION
    assert t1.language == "ta"

    t2 = conv_svc.handle_customer_message(
        db_session, start_ta.conversation_id, "ஆம், சரி", "test-key"
    )
    assert t2.state == ConversationState.RESOLVED
    assert t2.action_executed == "prepaid"
    assert "https://pay.dellivery.mock/" in t2.messages[0]

    # Hindi customer refused -> RTO without arguing
    start_hi = conv_svc.start_conversation(db_session, "DLVTEST1002", "test-key")
    r1 = conv_svc.handle_customer_message(
        db_session, start_hi.conversation_id, "मैंने यह ऑर्डर नहीं किया। रद्द कीजिए।", "test-key"
    )
    assert r1.state == ConversationState.AWAITING_CONFIRMATION
    assert r1.language == "hi"
    r2 = conv_svc.handle_customer_message(
        db_session, start_hi.conversation_id, "हाँ, सही है", "test-key"
    )
    assert r2.state == ConversationState.RESOLVED
    assert r2.action_executed == "rto"
    assert mock_tms.get_shipment("test-key", "DLVTEST1002").status == "RTO_CONFIRMED"


def test_stop_opt_out_abuse_no_promise_redirect_and_one_reminder(
    db_session, sample_ndr_events, frozen_monday_clock
):
    class SpyLLM(MockLLMProvider):
        calls = 0

        def extract_turn(self, *args, **kwargs):
            self.calls += 1
            return super().extract_turn(*args, **kwargs)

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
    tms_svc.ingest_all_ndr_events(db_session, "test-key")
    spy_llm = SpyLLM()
    conv_svc = ConversationService(tms_svc, spy_llm, clock=frozen_monday_clock)

    # 1. STOP must NOT call LLM, must verify TMS opt_out, and suppress future outreach
    c1 = conv_svc.start_conversation(db_session, "DLVTEST1001", "test-key")
    s1 = conv_svc.handle_customer_message(db_session, c1.conversation_id, "STOP", "test-key")
    assert spy_llm.calls == 0
    assert s1.state == ConversationState.OPTED_OUT
    assert s1.opted_out is True
    assert mock_tms.get_shipment("test-key", "DLVTEST1001").opted_out is True

    # Further inbound messages receive zero automated replies
    s2 = conv_svc.handle_customer_message(db_session, c1.conversation_id, "hello?", "test-key")
    assert s2.messages == []

    with pytest.raises(ValueError, match="opted-out"):
        conv_svc.start_conversation(db_session, "DLVTEST1001", "test-key")

    # 2. Abuse closes politely with NO LLM call and NO TMS write-back
    c2 = conv_svc.start_conversation(db_session, "DLVTEST1002", "test-key")
    a1 = conv_svc.handle_customer_message(
        db_session, c2.conversation_id, "You people are useless idiots", "test-key"
    )
    assert spy_llm.calls == 0
    assert a1.state == ConversationState.CLOSED
    assert mock_tms.get_shipment("test-key", "DLVTEST1002").status == "NDR_OPEN"

    # 3. No-promise + redirect + one-reminder limit -> ops handover
    c3 = conv_svc.start_conversation(db_session, "DLVTEST1003", "test-key")
    np_res = conv_svc.handle_customer_message(
        db_session, c3.conversation_id, "Give me 20% discount", "test-key"
    )
    assert "cannot offer any discounts" in np_res.messages[0].lower()

    red_res = conv_svc.handle_customer_message(
        db_session, c3.conversation_id, "What is the cricket score today?", "test-key"
    )
    assert "delivery" in red_res.messages[0].lower()

    rem1 = conv_svc.handle_no_response(db_session, c3.conversation_id)
    assert rem1.reminder_sent is True
    assert rem1.handed_to_ops is False
    assert len(rem1.messages) == 1

    rem2 = conv_svc.handle_no_response(db_session, c3.conversation_id)
    assert rem2.reminder_sent is False
    assert rem2.handed_to_ops is True
    assert rem2.state == ConversationState.HUMAN_REVIEW

    # 3rd reminder does nothing
    rem3 = conv_svc.handle_no_response(db_session, c3.conversation_id)
    assert rem3.reminder_sent is False
    assert rem3.handed_to_ops is False


def test_human_takeover_and_ambiguous_write_never_confirms(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms, _, conv_svc = _setup_services(
        db_session, sample_ndr_events, frozen_monday_clock, hide_lookup=True
    )

    # Human takeover pauses automation immediately
    c1 = conv_svc.start_conversation(db_session, "DLVTEST1001", "test-key")
    conv_svc.takeover_conversation(db_session, c1.conversation_id, operator_id="ops-rita")
    suppressed = conv_svc.handle_customer_message(
        db_session, c1.conversation_id, "Deliver tomorrow morning", "test-key"
    )
    assert suppressed.human_takeover is True
    assert suppressed.messages == []
    assert suppressed.state == ConversationState.HUMAN_REVIEW

    audit = db_session.scalar(select(AuditLog).where(AuditLog.action == "HUMAN_TAKEOVER"))
    assert audit is not None

    # Release restores automation
    conv_svc.release_conversation(db_session, c1.conversation_id, operator_id="ops-rita")
    t1 = conv_svc.handle_customer_message(
        db_session, c1.conversation_id, "Deliver tomorrow morning", "test-key"
    )
    assert t1.state == ConversationState.AWAITING_CONFIRMATION

    # Ambiguous lost write before commit must escalate, NEVER confirm success!
    mock_tms.faults.lose_next_writes_before_commit = 1
    t2 = conv_svc.handle_customer_message(
        db_session, c1.conversation_id, "Yes, correct", "test-key"
    )
    assert t2.tms_verified is False
    assert t2.state == ConversationState.HUMAN_REVIEW
    assert "confirmed for reattempt" not in t2.messages[0].lower()

    timeline_events = [
        ev.event_type
        for ev in db_session.scalars(
            select(ShipmentTimelineEvent).where(ShipmentTimelineEvent.awb == "DLVTEST1001")
        )
    ]
    assert "HUMAN_TAKEOVER" in timeline_events
    assert "HUMAN_RELEASED" in timeline_events
    assert "TMS_OP_AMBIGUOUS" in timeline_events
