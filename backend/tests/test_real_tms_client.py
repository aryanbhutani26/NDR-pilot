import json
from datetime import date, datetime

import httpx
import pytest

from app.core.clock import IST, FrozenClock
from app.integrations.tms.base import (
    AddressUpdateRequest,
    OptOutRequest,
    PaymentLinkRequest,
    ReattemptRequest,
    RTORequest,
    TMSAmbiguousWriteError,
    TMSNotFoundError,
    TMSRateLimitError,
    TMSTransientError,
    TMSValidationError,
)
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.integrations.tms.real_client import RealTMSClient
from app.models import TmsOperation
from app.models.enums import ShipmentStatus, TmsOperationStatus
from app.services.tms_service import ReliableTMSService


def test_real_tms_client_contract_and_error_mapping():
    captured_requests: list[tuple[str, str, dict, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else {}
        captured_requests.append(
            (request.method, str(request.url), dict(request.headers), body)
        )
        path = request.url.path

        if path == "/v1/ndr":
            if request.url.params.get("awb") == "DLVS999":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "ndr_id": "NDRS999",
                                "awb": "DLVS999",
                                "brand": "Wakefit",
                                "reason_code": "COD_NOT_READY",
                                "courier_remark": "Cash not ready",
                                "attempt_no": 1,
                                "attempted_at": "2026-12-21T10:00:00Z",
                                "payment_mode": "COD",
                                "cod_amount": 499,
                                "customer": {
                                    "name": "Test User",
                                    "phone": "9000000001",
                                    "preferred_language": "hi",
                                },
                                "address": {
                                    "line1": "10 MG Road",
                                    "city": "Bengaluru",
                                    "pincode": "560038",
                                },
                                "items": [{"sku": "SKU1", "name": "Pillow", "qty": 1}],
                            }
                        ],
                        "page": 1,
                        "per_page": 1,
                        "total": 1,
                        "next_page": None,
                    },
                )
            page = int(request.url.params.get("page", "1"))
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": f"NDRP{page}",
                            "awb": f"DLVP{page}",
                            "brand": "boAt",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "courier_remark": "No answer",
                            "attempt_no": 1,
                            "attempted_at": "2026-12-21T09:00:00Z",
                            "payment_mode": "COD",
                            "cod_amount": 399,
                            "customer": {
                                "name": "A",
                                "phone": "9000000002",
                                "preferred_language": "en",
                            },
                            "address": {
                                "line1": "12 St",
                                "city": "Mumbai",
                                "pincode": "400013",
                            },
                            "items": [{"sku": "S1", "name": "Item", "qty": 1}],
                        }
                    ],
                    "page": page,
                    "per_page": 50,
                    "total": 2,
                    "next_page": 2 if page == 1 else None,
                },
            )

        if path == "/v1/pincodes/560038":
            return httpx.Response(
                200, json={"pincode": "560038", "valid": True, "serviceable": True}
            )
        if path == "/v1/pincodes/40002":
            return httpx.Response(
                200, json={"pincode": "40002", "valid": False, "serviceable": False}
            )
        if path == "/v1/shipments/DLV404":
            return httpx.Response(
                404, json={"error": {"code": "NOT_FOUND", "message": "No such shipment"}}
            )
        if path == "/v1/shipments/DLV429/reattempt":
            return httpx.Response(429, headers={"Retry-After": "3"})
        if path == "/v1/shipments/DLV500/reattempt":
            return httpx.Response(503, json={"error": {"message": "flaky upstream"}})
        if path == "/v1/shipments/DLVS1/reattempt":
            return httpx.Response(
                200,
                json={
                    "awb": "DLVS1",
                    "status": "REATTEMPT_SCHEDULED",
                    "next_attempt": {"date": "2026-12-22", "slot": "morning"},
                },
            )
        if path == "/v1/shipments/DLVS1/address":
            if body.get("pincode") == "40002":
                return httpx.Response(
                    422, json={"error": {"code": "BAD_PINCODE", "message": "6 digits"}}
                )
            return httpx.Response(
                200,
                json={
                    "awb": "DLVS1",
                    "status": "NDR",
                    "address": {
                        "line1": body["line1"],
                        "landmark": body["landmark"],
                        "city": "Bengaluru",
                        "pincode": body["pincode"],
                    },
                },
            )
        if path == "/v1/shipments/DLVS1/payment-mode":
            return httpx.Response(
                200,
                json={
                    "awb": "DLVS1",
                    "status": "NDR",
                    "payment_mode": "PREPAID_PENDING",
                    "payment_link": "https://pay.dellivery.example/DLVS1",
                },
            )
        if path == "/v1/shipments/DLVS1/rto":
            return httpx.Response(200, json={"awb": "DLVS1", "status": "RTO_CONFIRMED"})
        if path == "/v1/shipments/DLVS1/opt-out":
            return httpx.Response(
                200, json={"awb": "DLVS1", "status": "NDR", "opted_out": True}
            )
        if path == "/v1/shipments/DLVS1":
            return httpx.Response(
                200,
                json={
                    "awb": "DLVS1",
                    "brand": "Wakefit",
                    "status": "NDR",
                    "payment_mode": "PREPAID_PENDING",
                    "cod_amount": 399,
                    "address": {
                        "line1": "Flat 9",
                        "landmark": "Park",
                        "city": "Bengaluru",
                        "pincode": "560038",
                    },
                    "next_attempt": None,
                    "opted_out": False,
                    "payment_link": "https://pay.dellivery.example/DLVS1",
                    "timeline": [
                        {
                            "at": "2026-12-21T10:00:00Z",
                            "event": "DELIVERY_FAILED",
                            "detail": "COD_NOT_READY",
                        }
                    ],
                },
            )
        raise AssertionError(f"Unexpected path {path}")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    tms = RealTMSClient(
        base_url="https://d2fx6o52qv8n2b.cloudfront.net",
        client=http_client,
    )

    p1 = tms.list_ndr_events("secret-k", page=1, page_size=50)
    assert p1.has_next is True
    assert p1.items[0].awb == "DLVP1"

    p2 = tms.list_ndr_events("secret-k", page=2, page_size=50)
    assert p2.has_next is False

    by_awb = tms.get_ndr_by_awb("secret-k", "DLVS999")
    assert by_awb is not None
    assert by_awb.customer.preferred_language == "hi"

    assert tms.check_pincode("secret-k", "560038").serviceable is True
    assert tms.check_pincode("secret-k", "40002").serviceable is False

    re_res = tms.schedule_reattempt(
        "secret-k",
        ReattemptRequest(
            awb="DLVS1",
            scheduled_date=date(2026, 12, 22),
            slot="morning",
            notes="customer requested",
        ),
        idempotency_key="idem-re-1",
    )
    assert re_res.reattempt_date == date(2026, 12, 22)
    assert re_res.reattempt_slot == "morning"

    addr_res = tms.update_address(
        "secret-k",
        AddressUpdateRequest(
            awb="DLVS1",
            line1="Flat 9, Park St",
            landmark="SBI ATM",
            pincode="560038",
        ),
        idempotency_key="idem-addr-1",
    )
    assert addr_res.updated_pincode == "560038"

    pay_res = tms.create_payment_link(
        "secret-k",
        PaymentLinkRequest(awb="DLVS1", amount_inr=399),
        idempotency_key="idem-pay-1",
    )
    assert pay_res.payment_link_url == "https://pay.dellivery.example/DLVS1"

    rto_res = tms.mark_rto(
        "secret-k",
        RTORequest(awb="DLVS1", reason="CUSTOMER_REFUSED"),
        idempotency_key="idem-rto-1",
    )
    assert rto_res.action == "rto"

    opt_res = tms.opt_out(
        "secret-k", OptOutRequest(awb="DLVS1"), idempotency_key="idem-opt-1"
    )
    assert opt_res.action == "opt_out"

    ship = tms.get_shipment("secret-k", "DLVS1")
    assert ship.status == "PREPAID_LINK_SENT"
    assert ship.payment_link_url == "https://pay.dellivery.example/DLVS1"
    assert ship.latest_reason_code == "COD_NOT_READY"

    with pytest.raises(TMSNotFoundError):
        tms.get_shipment("secret-k", "DLV404")

    with pytest.raises(TMSRateLimitError) as rle:
        tms.schedule_reattempt(
            "secret-k",
            ReattemptRequest(awb="DLV429", scheduled_date=date(2026, 12, 22), slot="morning"),
            idempotency_key="k1",
        )
    assert rle.value.retry_after == 3.0

    with pytest.raises(TMSTransientError):
        tms.schedule_reattempt(
            "secret-k",
            ReattemptRequest(awb="DLV500", scheduled_date=date(2026, 12, 22), slot="morning"),
            idempotency_key="k2",
        )

    with pytest.raises(TMSValidationError):
        tms.update_address(
            "secret-k",
            AddressUpdateRequest(
                awb="DLVS1", line1="Flat 9", landmark="Park", pincode="40002"
            ),
            idempotency_key="k3",
        )

    # Confirm exact Authorization and Idempotency-Key headers were attached to POST writes
    post_headers = [h for m, _, h, _ in captured_requests if m == "POST"]
    assert all(h.get("authorization") == "Bearer secret-k" for h in post_headers)
    assert all("idempotency-key" in h for h in post_headers)


def test_real_tms_read_timeout_triggers_ambiguous_write_and_reconciles(db_session):
    clock = FrozenClock(datetime(2026, 12, 21, 10, 0, 0, tzinfo=IST))
    shipment_state = {
        "awb": "DLVREALAMB1",
        "brand": "Wakefit",
        "status": "NDR",
        "payment_mode": "COD",
        "cod_amount": 599,
        "address": {
            "line1": "108 Civil Lines",
            "city": "Bengaluru",
            "pincode": "560038",
        },
        "next_attempt": None,
        "opted_out": False,
        "timeline": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDRREAL1",
                            "awb": "DLVREALAMB1",
                            "brand": "Wakefit",
                            "reason_code": "ADDRESS_ISSUE",
                            "courier_remark": "Landmark unclear",
                            "attempt_no": 1,
                            "attempted_at": "2026-12-21T09:00:00Z",
                            "payment_mode": "COD",
                            "cod_amount": 599,
                            "customer": {
                                "name": "Test User",
                                "phone": "9000000010",
                                "preferred_language": "en",
                            },
                            "address": shipment_state["address"],
                            "items": [{"sku": "SKU1", "name": "Lamp", "qty": 1}],
                        }
                    ],
                    "page": 1,
                    "per_page": 50,
                    "total": 1,
                    "next_page": None,
                },
            )
        if path == "/v1/pincodes/560038":
            return httpx.Response(
                200, json={"pincode": "560038", "valid": True, "serviceable": True}
            )
        if path == "/v1/shipments/DLVREALAMB1/address":
            # Server applies write, then response read times out!
            body = json.loads(request.content.decode())
            shipment_state["address"] = {
                "line1": body["line1"],
                "landmark": body["landmark"],
                "city": "Bengaluru",
                "pincode": body["pincode"],
            }
            shipment_state["timeline"].append(
                {"at": "2026-12-21T10:01:00Z", "event": "ADDRESS_UPDATED", "detail": "ok"}
            )
            raise httpx.ReadTimeout("Simulated lost response after write", request=request)
        if path == "/v1/shipments/DLVREALAMB1":
            return httpx.Response(200, json=shipment_state)
        raise AssertionError(f"Unexpected {path}")

    real_tms = RealTMSClient(
        base_url="https://d2fx6o52qv8n2b.cloudfront.net",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(TMSAmbiguousWriteError):
        real_tms.update_address(
            "k",
            AddressUpdateRequest(
                awb="DLVREALAMB1",
                line1="Flat 99, New St",
                landmark="Metro Gate",
                pincode="560038",
            ),
            idempotency_key="direct-amb-test",
        )

    # Reset state cleanly for end-to-end ReliableTMSService ingestion + reconciliation
    shipment_state["address"] = {
        "line1": "108 Civil Lines",
        "city": "Bengaluru",
        "pincode": "560038",
    }
    shipment_state["timeline"] = []

    svc = ReliableTMSService(
        adapter=real_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=100, sleep_fn=lambda _: None),
        clock=clock,
        sleep_fn=lambda _: None,
    )
    svc.ingest_all_ndr_events(db_session, "real-key")

    res = svc.update_address(
        db=db_session,
        api_key="real-key",
        awb="DLVREALAMB1",
        line1="Flat 302, Green Park",
        landmark="SBI ATM",
        pincode="560038",
        idempotency_key="addr-amb-1",
    )
    assert res.verified is True
    assert res.operation.status == TmsOperationStatus.VERIFIED
    assert res.operation.tms_operation_ref is not None
    assert db_session.query(TmsOperation).count() == 1
    assert res.operation.shipment.current_status == ShipmentStatus.ADDRESS_UPDATED
