from datetime import date, timedelta

import pytest

from app.integrations.tms import (
    AddressUpdateRequest,
    MockFaultConfig,
    MockTMSClient,
    OptOutRequest,
    PaymentLinkRequest,
    ReattemptRequest,
    RTORequest,
    TMSAmbiguousWriteError,
    TMSDuplicateOperationError,
    TMSRateLimitError,
    TMSTransientError,
    TMSValidationError,
)


def test_mock_tms_paginates_all_2000_seeded_events(dataset_path):
    client = MockTMSClient(
        dataset_path=dataset_path,
        fault_config=MockFaultConfig(rate_limit_per_min=100),
    )
    seen_ids: set[str] = set()
    page = 1
    while True:
        batch = client.list_ndr_events("test-key", page=page, page_size=50)
        assert batch.total == 2000
        assert len(batch.items) == 50
        seen_ids.update(item.ndr_id for item in batch.items)
        if not batch.has_next:
            break
        page += 1

    assert page == 40
    assert len(seen_ids) == 2000

    with pytest.raises(TMSValidationError):
        client.list_ndr_events("test-key", page=1, page_size=51)


def test_mock_tms_rate_limit_enforced_per_key(sample_ndr_events):
    now = [100.0]
    client = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=30),
    )
    client.set_time_fn(lambda: now[0])

    for _ in range(30):
        client.list_ndr_events("key-alpha", page=1, page_size=50)

    with pytest.raises(TMSRateLimitError):
        client.list_ndr_events("key-alpha", page=1, page_size=50)

    # A separate API key has an independent quota
    res = client.list_ndr_events("key-beta", page=1, page_size=50)
    assert len(res.items) == 3

    # Advancing 61s resets the sliding window for key-alpha
    now[0] += 61.0
    res2 = client.list_ndr_events("key-alpha", page=1, page_size=50)
    assert len(res2.items) == 3


def test_mock_tms_dropped_webhooks_vs_polling(sample_ndr_events):
    client = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(dropped_webhook_probability=1.0),
    )
    assert client.pop_pending_webhooks() == []
    polled = client.list_ndr_events("key-1", page=1, page_size=50)
    assert len(polled.items) == 3


def test_mock_tms_pincode_validation_and_idempotent_writes(sample_ndr_events, frozen_monday_clock):
    client = MockTMSClient(events=sample_ndr_events, clock=frozen_monday_clock)

    bad_pin = client.check_pincode("k", "41102")
    assert not bad_pin.serviceable
    assert bad_pin.reason == "INVALID_PINCODE_FORMAT"

    unserv = client.check_pincode("k", "999999")
    assert not unserv.serviceable
    assert unserv.reason == "PINCODE_NOT_SERVICEABLE"

    good_pin = client.check_pincode("k", "560038")
    assert good_pin.serviceable

    req = ReattemptRequest(
        awb="DLVTEST1001",
        scheduled_date=frozen_monday_clock.today() + timedelta(days=1),
        slot="evening",
    )
    first = client.schedule_reattempt("k", req, idempotency_key="idem-1")
    assert first.status == "SUCCESS"

    # Replaying with the same idempotency key returns REPLAYED without double booking
    replay = client.schedule_reattempt("k", req, idempotency_key="idem-1")
    assert replay.status == "REPLAYED"
    assert replay.operation_ref == first.operation_ref

    # Different idempotency key on same AWB must be rejected
    with pytest.raises(TMSDuplicateOperationError):
        client.schedule_reattempt("k", req, idempotency_key="idem-2")


def test_mock_tms_transient_500_and_lost_write_simulation(sample_ndr_events, frozen_monday_clock):
    client = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(fail_next_writes_500=1, lose_next_write_responses=1),
        clock=frozen_monday_clock,
    )
    req = ReattemptRequest(
        awb="DLVTEST1001",
        scheduled_date=date(2026, 12, 22),
        slot="morning",
    )
    with pytest.raises(TMSTransientError):
        client.schedule_reattempt("k", req, idempotency_key="idem-err")

    # Next call commits on MockTMS then drops the HTTP response
    with pytest.raises(TMSAmbiguousWriteError):
        client.schedule_reattempt("k", req, idempotency_key="idem-lost")

    shipment = client.get_shipment("k", "DLVTEST1001")
    assert shipment.status == "REATTEMPT_SCHEDULED"
    assert shipment.reattempt_date == date(2026, 12, 22)
    assert shipment.reattempt_slot == "morning"

    # Other transactional operations work cleanly
    addr_res = client.update_address(
        "k",
        AddressUpdateRequest(
            awb="DLVTEST1002",
            line1="Flat 302, Shanti Apartments",
            landmark="SBI ATM",
            pincode="110016",
        ),
        idempotency_key="idem-addr",
    )
    assert addr_res.updated_pincode == "110016"

    pay_res = client.create_payment_link(
        "k", PaymentLinkRequest(awb="DLVTEST1003", amount_inr=749), idempotency_key="idem-pay"
    )
    assert pay_res.payment_link_url is not None

    rto_res = client.mark_rto("k", RTORequest(awb="DLVTEST1002", reason="NOT_ORDERED"), "idem-rto")
    assert rto_res.status == "SUCCESS"

    opt_res = client.opt_out("k", OptOutRequest(awb="DLVTEST1003"), "idem-opt")
    assert opt_res.status == "SUCCESS"
    assert client.get_shipment("k", "DLVTEST1003").opted_out is True
