
import pytest
from sqlalchemy import func, select

from app.integrations.llm import MockLLMProvider
from app.integrations.tms import MockFaultConfig, MockTMSClient
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.models import BrandConfig, Conversation, ShipmentTimelineEvent, TmsOperation
from app.models.enums import ConversationState
from app.services.brand_config import (
    PILOT_BRAND_NAMES,
    BrandConfigService,
    BrandPolicyValidationError,
)
from app.services.conversation_service import ConversationService
from app.services.tms_service import ReliableTMSService


def _setup_conv_env(db_session, events, clock):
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
    tms_svc.ingest_all_ndr_events(db_session, "k")
    brand_svc = BrandConfigService()
    conv_svc = ConversationService(tms_svc, MockLLMProvider(), clock=clock, brand_service=brand_svc)
    return mock_tms, brand_svc, conv_svc


def test_seed_10_pilot_brands_idempotent_and_preserves_operator_updates(
    db_session, dataset_path
):
    brand_svc = BrandConfigService()

    r1 = brand_svc.seed_pilot_brands(db_session, dataset_path=dataset_path)
    assert len(r1.created) == 10
    assert set(r1.created) == set(PILOT_BRAND_NAMES)
    assert r1.preserved == []

    # Operator customizes boAt
    brand_svc.upsert_brand_config(
        db_session,
        brand_name="boAt",
        tone="formal_concise",
        default_language="en",
        supported_languages=["en", "hi"],
        enabled_actions=["reattempt", "rto", "opt_out"],
    )

    # Re-running seed must create 0 duplicates and preserve boAt's operator settings
    r2 = brand_svc.seed_pilot_brands(db_session, dataset_path=dataset_path)
    assert r2.created == []
    assert len(r2.preserved) == 10
    assert db_session.scalar(select(func.count(BrandConfig.id))) == 10

    boat = db_session.scalar(select(BrandConfig).where(BrandConfig.name == "boAt"))
    assert boat.tone == "formal_concise"
    assert boat.supported_languages == ["en", "hi"]
    assert boat.policy_version == 2


def test_strict_brand_policy_validation_and_corrupt_row_restrictive_fallback(db_session):
    brand_svc = BrandConfigService()

    # Contradictory default_language
    with pytest.raises(BrandPolicyValidationError):
        brand_svc.upsert_brand_config(
            db_session,
            brand_name="boAt",
            default_language="ta",
            supported_languages=["en", "hi"],
        )

    # Attempting to increase reminders above global max 1
    with pytest.raises(BrandPolicyValidationError):
        brand_svc.upsert_brand_config(
            db_session,
            brand_name="boAt",
            reminder_policy={"max_reminders": 3, "silence_minutes": 15},
        )

    # Attempting to relax global restrictions
    with pytest.raises(BrandPolicyValidationError):
        brand_svc.upsert_brand_config(
            db_session,
            brand_name="boAt",
            restrictions={"allow_discounts": True},
        )
    with pytest.raises(BrandPolicyValidationError):
        brand_svc.upsert_brand_config(
            db_session,
            brand_name="boAt",
            restrictions={"require_confirmation": False},
        )

    # Forbidden discount promise inside custom brand template
    with pytest.raises(BrandPolicyValidationError):
        brand_svc.upsert_brand_config(
            db_session,
            brand_name="boAt",
            templates={"opener_CUSTOMER_NOT_REACHABLE": {"en": "Get 20% discount today!"}},
        )

    # Unknown brand uses conservative pilot default
    unknown = brand_svc.resolve_for_brand(db_session, "UnseededBrand")
    assert unknown.resolution_source == "unknown_brand_default"
    assert unknown.is_action_enabled("reattempt") is True

    # Corrupted/invalid DB row fails safely to restrictive policy (NOT permissive)
    db_session.add(
        BrandConfig(
            name="CorruptBrand",
            policy_version=1,
            tone="empathetic_concise",
            default_language="ta",
            supported_languages=["en"],  # contradiction!
            enabled_actions=["reattempt", "prepaid"],
            active=True,
        )
    )
    db_session.commit()
    restrictive = brand_svc.resolve_for_brand(db_session, "CorruptBrand")
    assert restrictive.resolution_source == "invalid_brand_restrictive_fallback"
    assert restrictive.is_action_enabled("reattempt") is False
    assert restrictive.is_action_enabled("opt_out") is True


def test_disabled_action_rejection_and_no_silent_substitution(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms, brand_svc, conv_svc = _setup_conv_env(
        db_session, sample_ndr_events, frozen_monday_clock
    )
    # Plum only permits reattempt & rto; prepaid is disabled
    brand_svc.upsert_brand_config(
        db_session,
        brand_name="Plum",
        enabled_actions=["reattempt", "rto", "opt_out"],
    )

    start = conv_svc.start_conversation(db_session, "DLVTEST1003", "k")
    turn = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "Send me a UPI link to pay online", "k"
    )
    # Must escalate safely; must NEVER execute prepaid or substitute reattempt!
    assert turn.state == ConversationState.HUMAN_REVIEW
    assert turn.human_takeover is True
    assert turn.tms_verified is False
    assert db_session.scalar(select(func.count(TmsOperation.id))) == 0
    assert mock_tms.get_shipment("k", "DLVTEST1003").status == "NDR_OPEN"

    events = [
        e.event_type
        for e in db_session.scalars(
            select(ShipmentTimelineEvent).where(ShipmentTimelineEvent.awb == "DLVTEST1003")
        )
    ]
    assert "BRAND_ACTION_DISABLED" in events


def test_language_restriction_distinguishes_preferred_vs_detected_and_unsupported(
    db_session, sample_ndr_events, frozen_monday_clock
):
    _, brand_svc, conv_svc = _setup_conv_env(db_session, sample_ndr_events, frozen_monday_clock)
    # DLVTEST1002 has preferred_language='hi', but brand boAt is configured for English only
    brand_svc.upsert_brand_config(
        db_session,
        brand_name="boAt",
        default_language="en",
        supported_languages=["en"],
        escalation_rules={"escalate_on_unsupported_language": False},
    )

    # Opener must use brand's allowed default ('en'), ignoring unsupported preferred_language ('hi')
    start = conv_svc.start_conversation(db_session, "DLVTEST1002", "k")
    assert start.language == "en"

    # Customer replies in Hindi (restricted for this brand) -> clarification, no transactional write
    t1 = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "कल शाम को भेज दीजिए।", "k"
    )
    assert t1.language == "en"
    assert "en" in t1.messages[0]
    assert db_session.scalar(select(func.count(TmsOperation.id))) == 0

    # Customer replies in an unsupported non-Hindi/non-Tamil script (e.g. French / Bengali)
    t2 = conv_svc.handle_customer_message(
        db_session, start.conversation_id, "দয়া করে আগামীকাল পাঠান", "k"
    )
    assert t2.language == "en"
    assert db_session.scalar(select(func.count(TmsOperation.id))) == 0


def test_custom_templates_global_safety_immutability_and_policy_snapshot_isolation(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms, brand_svc, conv_svc = _setup_conv_env(
        db_session, sample_ndr_events, frozen_monday_clock
    )
    # Bewakoof omits 'opt_out' in input & provides custom opener template
    brand_svc.upsert_brand_config(
        db_session,
        brand_name="Bewakoof",
        enabled_actions=["reattempt", "address_update"],
        templates={
            "opener_CUSTOMER_NOT_REACHABLE": {
                "en": (
                    "Hello from {brand}! Order {awb} (Rs {cod_amount}) missed delivery. "
                    "Reply with slot."
                )
            }
        },
    )

    # Start conversation 1 under policy v1 (reattempt enabled)
    c1 = conv_svc.start_conversation(db_session, "DLVTEST1001", "k")
    assert "Hello from Bewakoof! Order DLVTEST1001" in c1.messages[0]

    conv1 = db_session.get(Conversation, c1.conversation_id)
    assert conv1.brand_policy_snapshot is not None
    assert conv1.brand_policy_snapshot["policy_version"] == 1
    # Global invariant forced opt_out into enabled_actions even when omitted
    assert "opt_out" in conv1.brand_policy_snapshot["enabled_actions"]

    # Operator updates Bewakoof to v2 disabling 'reattempt'
    brand_svc.upsert_brand_config(
        db_session,
        brand_name="Bewakoof",
        enabled_actions=["address_update"],
    )

    # Existing conversation c1 MUST still honor its v1 snapshot and complete reattempt!
    t1 = conv_svc.handle_customer_message(
        db_session, c1.conversation_id, "Deliver tomorrow morning", "k"
    )
    assert t1.state == ConversationState.AWAITING_CONFIRMATION
    t2 = conv_svc.handle_customer_message(db_session, c1.conversation_id, "Yes, correct", "k")
    assert t2.state == ConversationState.RESOLVED
    assert t2.tms_verified is True

    # New NDR event c2 starts under v2 -> reattempt disabled, STOP still works!
    from datetime import datetime

    from app.core.clock import IST
    from app.integrations.tms.base import AddressDTO, CustomerDTO, ItemDTO, NDREventDTO

    extra_ev = NDREventDTO(
        ndr_id="NDRTEST001B",
        awb="DLVTEST1001B",
        brand="Bewakoof",
        reason_code="CUSTOMER_NOT_REACHABLE",
        courier_remark="Second order missed delivery",
        attempt_no=1,
        attempted_at=datetime(2026, 12, 21, 9, 5, 0, tzinfo=IST),
        payment_mode="COD",
        cod_amount=499,
        customer=CustomerDTO(name="Second User", phone="9876501111", preferred_language="en"),
        address=AddressDTO(line1="12 MG Road", city="Bengaluru", pincode="560038"),
        items=[ItemDTO(sku="SKU1", name="T-shirt", qty=1)],
    )
    mock_tms._events.append(extra_ev)  # type: ignore[attr-defined]
    mock_tms._shipments["DLVTEST1001B"] = mock_tms._shipments["DLVTEST1001"].model_copy(
        update={
            "awb": "DLVTEST1001B",
            "status": "NDR_OPEN",
            "opted_out": False,
            "reattempt_date": None,
            "reattempt_slot": None,
        }
    )
    conv_svc._tms._persist_ndr_event(db_session, extra_ev)
    db_session.commit()

    c2 = conv_svc.start_conversation(db_session, "DLVTEST1001B", "k")
    conv2 = db_session.get(Conversation, c2.conversation_id)
    assert conv2.brand_policy_snapshot["policy_version"] == 2

    # STOP must still work even when omitted from enabled_actions!
    stop_res = conv_svc.handle_customer_message(db_session, c2.conversation_id, "STOP", "k")
    assert stop_res.state == ConversationState.OPTED_OUT
    assert mock_tms.get_shipment("k", "DLVTEST1001B").opted_out is True
