import logging
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.logging import PIIRedactingFilter
from app.core.pii import mask_phone, redact_text, sanitize_dict
from app.integrations.llm import MockLLMProvider
from app.integrations.tms import (
    MockFaultConfig,
    MockTMSClient,
    TMSDuplicateOperationError,
    TMSValidationError,
)
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.models import NdrEvent, Shipment, ShipmentStatus, ShipmentTimelineEvent, TmsOperation
from app.models.enums import TmsOperationStatus
from app.services.tms_service import ReliableTMSService


def test_ingest_2000_events_and_idempotent_repoll(db_session, dataset_path, frozen_monday_clock):
    mock_tms = MockTMSClient(
        dataset_path=dataset_path,
        fault_config=MockFaultConfig(rate_limit_per_min=500, fail_next_reads_500=2),
        clock=frozen_monday_clock,
    )
    sleeps: list[float] = []
    service = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=sleeps.append),
        max_retries=3,
        base_backoff_seconds=0.05,
        clock=frozen_monday_clock,
        sleep_fn=sleeps.append,
    )

    summary = service.ingest_all_ndr_events(db_session, api_key="ingest-key", page_size=50)
    assert summary.pages_fetched == 40
    assert summary.events_seen == 2000
    assert summary.events_created == 2000
    assert len(sleeps) >= 2  # retried the 2 injected 500s

    # Re-polling must be completely idempotent
    summary2 = service.ingest_all_ndr_events(db_session, api_key="ingest-key", page_size=50)
    assert summary2.events_created == 0
    assert db_session.scalar(select(func.count(NdrEvent.id))) == 2000
    assert db_session.scalar(select(func.count(Shipment.id))) == 2000


def test_lost_write_reconciliation_and_no_duplicate_booking(
    db_session, sample_ndr_events, frozen_monday_clock
):
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(
            rate_limit_per_min=100,
            fail_next_writes_500=1,
            lose_next_write_responses=2,
        ),
        clock=frozen_monday_clock,
    )
    sleeps: list[float] = []
    service = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=100, sleep_fn=sleeps.append),
        max_retries=3,
        base_backoff_seconds=0.05,
        clock=frozen_monday_clock,
        sleep_fn=sleeps.append,
    )
    service.ingest_all_ndr_events(db_session, api_key="test-key")

    target_date = frozen_monday_clock.today() + timedelta(days=1)
    # Call 1 hits transient 500 -> retries -> commits on TMS -> loses response -> reconciles!
    res = service.schedule_reattempt(
        db=db_session,
        api_key="test-key",
        awb="DLVTEST1001",
        scheduled_date=target_date,
        slot="evening",
        idempotency_key="SCHEDULE_REATTEMPT:DLVTEST1001:NDRTEST001",
    )
    assert res.verified is True
    assert res.requires_human_review is False
    assert res.operation.status == TmsOperationStatus.VERIFIED

    shipment = db_session.scalar(select(Shipment).where(Shipment.awb == "DLVTEST1001"))
    assert shipment.current_status == ShipmentStatus.REATTEMPT_SCHEDULED
    assert shipment.reattempt_date == target_date
    assert shipment.reattempt_slot == "evening"

    timeline_types = [
        ev.event_type
        for ev in db_session.scalars(
            select(ShipmentTimelineEvent)
            .where(ShipmentTimelineEvent.awb == "DLVTEST1001")
            .order_by(ShipmentTimelineEvent.created_at)
        )
    ]
    assert "TMS_OP_AMBIGUOUS" in timeline_types
    assert "TMS_OP_RECONCILED" in timeline_types

    # Replay with same key returns cached verified result without calling TMS again
    replay = service.schedule_reattempt(
        db=db_session,
        api_key="test-key",
        awb="DLVTEST1001",
        scheduled_date=target_date,
        slot="evening",
        idempotency_key="SCHEDULE_REATTEMPT:DLVTEST1001:NDRTEST001",
    )
    assert replay.verified is True
    assert replay.replayed is True

    # Conflicting key on same shipment must be rejected
    with pytest.raises(TMSDuplicateOperationError):
        service.schedule_reattempt(
            db=db_session,
            api_key="test-key",
            awb="DLVTEST1001",
            scheduled_date=target_date,
            slot="morning",
            idempotency_key="SCHEDULE_REATTEMPT:DLVTEST1001:DIFFERENT",
        )

    # Second lost write: address update must restore real address from TMS, not [REDACTED]
    addr_res = service.update_address(
        db=db_session,
        api_key="test-key",
        awb="DLVTEST1002",
        line1="Flat 302, Shanti Apartments",
        landmark="SBI ATM",
        pincode="110016",
        idempotency_key="UPDATE_ADDRESS:DLVTEST1002:NDRTEST002",
    )
    assert addr_res.verified is True
    ship2 = db_session.scalar(select(Shipment).where(Shipment.awb == "DLVTEST1002"))
    assert ship2.current_status == ShipmentStatus.ADDRESS_UPDATED
    assert ship2.address_line1 == "Flat 302, Shanti Apartments"
    assert ship2.address_landmark == "SBI ATM"
    assert ship2.address_pincode == "110016"

    # Stored TmsOperation request_payload must have PII masked
    op2 = db_session.scalar(
        select(TmsOperation).where(
            TmsOperation.idempotency_key == "UPDATE_ADDRESS:DLVTEST1002:NDRTEST002"
        )
    )
    assert op2.request_payload["line1"] == "[REDACTED]"

    # Invalid pincode rejected before write
    with pytest.raises(TMSValidationError):
        service.update_address(
            db=db_session,
            api_key="test-key",
            awb="DLVTEST1003",
            line1="101 Park Street",
            landmark="Near Metro",
            pincode="41102",
            idempotency_key="UPDATE_ADDRESS:DLVTEST1003:BADPIN",
        )

    # Delivery confirmation transitions REATTEMPT_SCHEDULED -> DELIVERED_RESCUED
    rescued = service.confirm_delivery_outcome(db_session, "DLVTEST1001", delivered=True)
    assert rescued.current_status == ShipmentStatus.DELIVERED_RESCUED
    assert rescued.delivered_at is not None


def test_pii_masking_logging_filter_and_mock_llm():
    assert mask_phone("9876543210") == "******3210"
    assert redact_text("Call me at +91 9876543210") == "Call me at [REDACTED_PHONE]"
    cleaned = sanitize_dict({"phone": "9876543210", "tms_api_key": "secret-123", "awb": "DLV1"})
    assert cleaned["phone"] == "******3210"
    assert cleaned["tms_api_key"] == "[REDACTED]"
    assert cleaned["awb"] == "DLV1"

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Customer phone 9876543210 token Bearer abcdefghijklmnopqrstuvwxyz",
        args=(),
        exc_info=None,
    )
    PIIRedactingFilter().filter(record)
    assert "9876543210" not in record.msg
    assert "abcdefghijklmnopqrstuvwxyz" not in record.msg

    llm = MockLLMProvider()
    extracted = llm.extract_turn(
        "Main ghar pe nahi tha, parso subah theek hai",
        "CUSTOMER_NOT_REACHABLE",
        "CONTACTED",
    )
    assert extracted.language == "hinglish"
    assert extracted.intent == "reattempt"
    assert extracted.day_offset == 2
    assert extracted.slot == "morning"
