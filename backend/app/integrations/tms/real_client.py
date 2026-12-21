"""Live Dellivery TMS REST client matching the verified sandbox HTTP contracts."""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx

from app.core.pii import sanitize_exception_message
from app.integrations.tms.base import (
    AddressDTO,
    AddressUpdateRequest,
    CustomerDTO,
    NDREventDTO,
    OptOutRequest,
    PaginatedNDREvents,
    PaymentLinkRequest,
    PincodeCheckDTO,
    ReattemptRequest,
    RTORequest,
    ShipmentDTO,
    TMSAdapter,
    TMSAmbiguousWriteError,
    TMSDuplicateOperationError,
    TMSError,
    TMSNotFoundError,
    TMSOperationResult,
    TMSRateLimitError,
    TMSTransientError,
    TMSValidationError,
)

MAX_REAL_PAGE_SIZE = 50


class RealTMSClient(TMSAdapter):
    """HTTP adapter for Dellivery TMS API (/v1/ndr, /v1/shipments, /v1/pincodes, /v1/webhooks)."""

    def __init__(
        self,
        base_url: str,
        timeout_seconds: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._client = client

    def _require_base_url(self) -> str:
        if not self.base_url:
            raise ValueError(
                "TMS_BASE_URL must be configured when TMS_MODE=real "
                "(e.g. https://d2fx6o52qv8n2b.cloudfront.net)."
            )
        return self.base_url

    def _request(
        self,
        method: str,
        path: str,
        *,
        api_key: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        is_write: bool = False,
        awb: str | None = None,
    ) -> dict[str, Any]:
        base = self._require_base_url()
        url = f"{base}{path}"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=self._timeout)
        try:
            resp = client.request(method, url, params=params, json=json_body, headers=headers)
        except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
            raise TMSTransientError(
                f"TMS connection failed: {sanitize_exception_message(exc, (api_key,))}"
            ) from exc
        except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError) as exc:
            if is_write:
                raise TMSAmbiguousWriteError(
                    "TMS write outcome uncertain after dispatch; requires reconciliation"
                ) from exc
            raise TMSTransientError(
                f"TMS read interrupted: {sanitize_exception_message(exc, (api_key,))}"
            ) from exc
        except httpx.HTTPError as exc:
            if is_write:
                raise TMSAmbiguousWriteError(
                    "TMS transport error during write; requires reconciliation"
                ) from exc
            raise TMSTransientError(
                f"TMS transport error: {sanitize_exception_message(exc, (api_key,))}"
            ) from exc
        finally:
            if owns_client:
                client.close()

        return self._parse_response(resp, awb=awb, api_key=api_key)

    def _parse_response(
        self,
        resp: httpx.Response,
        *,
        awb: str | None = None,
        api_key: str = "",
    ) -> dict[str, Any]:
        code = resp.status_code
        if code == 429:
            raw_ra = resp.headers.get("Retry-After", "2")
            try:
                retry_after = max(0.1, float(raw_ra))
            except ValueError:
                retry_after = 2.0
            raise TMSRateLimitError("TMS rate limit exceeded", retry_after=retry_after)

        if 500 <= code < 600:
            raise TMSTransientError(f"TMS upstream HTTP {code}", status_code=code)

        payload: dict[str, Any] = {}
        if resp.content:
            try:
                parsed = resp.json()
                if isinstance(parsed, dict):
                    payload = parsed
            except ValueError:
                payload = {}

        err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        err_msg = str(
            err_obj.get("message")
            or payload.get("detail")
            or payload.get("message")
            or f"HTTP {code}"
        )
        safe_msg = sanitize_exception_message(TMSError(err_msg), (api_key,))

        if code == 404:
            raise TMSNotFoundError(f"Shipment {awb or 'resource'} not found: {safe_msg}")
        if code == 409:
            raise TMSDuplicateOperationError(f"Duplicate/conflicting operation: {safe_msg}")
        if code in {400, 422}:
            raise TMSValidationError(f"TMS rejected input ({code}): {safe_msg}")
        if code in {401, 403}:
            raise TMSError(f"TMS authentication failed ({code})")
        if code >= 400:
            raise TMSError(f"Unexpected TMS HTTP {code}: {safe_msg}")
        return payload

    def list_ndr_events(
        self, api_key: str, page: int = 1, page_size: int = 50, status: str = "open"
    ) -> PaginatedNDREvents:
        per_page = max(1, min(page_size, MAX_REAL_PAGE_SIZE))
        data = self._request(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            params={"status": status, "page": page, "per_page": per_page},
        )
        items = [NDREventDTO.model_validate(item) for item in data.get("data", [])]
        return PaginatedNDREvents(
            items=items,
            page=int(data.get("page", page)),
            page_size=int(data.get("per_page", per_page)),
            total=int(data.get("total", len(items))),
            has_next=data.get("next_page") is not None,
        )

    def get_ndr_by_awb(self, api_key: str, awb: str) -> NDREventDTO | None:
        data = self._request(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            params={"awb": awb},
            awb=awb,
        )
        rows = data.get("data", [])
        if not rows:
            return None
        return NDREventDTO.model_validate(rows[0])

    def _to_shipment_dto(self, data: dict[str, Any], awb: str) -> ShipmentDTO:
        raw_status = str(data.get("status", "NDR"))
        opted_out = bool(data.get("opted_out", False))
        payment_link = data.get("payment_link") or data.get("payment_link_url")
        payment_mode = str(data.get("payment_mode", "COD"))
        timeline = data.get("timeline") or []

        # Normalize live sandbox statuses into canonical ShipmentDTO lifecycle states
        norm_status = raw_status
        if raw_status == "RTO_CONFIRMED":
            norm_status = "RTO_CONFIRMED"
        elif opted_out:
            norm_status = "OPTED_OUT"
        elif raw_status == "REATTEMPT_SCHEDULED":
            norm_status = "REATTEMPT_SCHEDULED"
        elif raw_status == "NDR" and (payment_link or payment_mode == "PREPAID_PENDING"):
            norm_status = "PREPAID_LINK_SENT"
        elif raw_status == "NDR" and any(
            isinstance(ev, dict) and ev.get("event") == "ADDRESS_UPDATED" for ev in timeline
        ):
            norm_status = "ADDRESS_UPDATED"

        next_attempt = data.get("next_attempt") or {}
        raw_date = next_attempt.get("date")
        reattempt_date = date.fromisoformat(raw_date) if raw_date else None
        reattempt_slot = next_attempt.get("slot")

        latest_reason: str | None = None
        for ev in timeline:
            if isinstance(ev, dict) and ev.get("event") == "DELIVERY_FAILED":
                latest_reason = ev.get("detail")

        addr_raw = data.get("address") or {}
        addr = AddressDTO(
            line1=str(addr_raw.get("line1", "")),
            city=str(addr_raw.get("city", "")),
            pincode=str(addr_raw.get("pincode", "")),
            landmark=addr_raw.get("landmark"),
        )
        cust_raw = data.get("customer")
        customer = (
            CustomerDTO.model_validate(cust_raw)
            if isinstance(cust_raw, dict)
            else CustomerDTO(name="Customer", phone="0000000000", preferred_language=None)
        )

        return ShipmentDTO(
            awb=str(data.get("awb", awb)),
            brand=str(data.get("brand", "Unknown")),
            payment_mode=payment_mode,
            cod_amount=int(data.get("cod_amount", 0)),
            customer=customer,
            address=addr,
            items=[],
            status=norm_status,
            opted_out=opted_out,
            reattempt_date=reattempt_date,
            reattempt_slot=reattempt_slot,
            payment_link_url=payment_link,
            latest_reason_code=latest_reason,
        )

    def get_shipment(self, api_key: str, awb: str) -> ShipmentDTO:
        data = self._request("GET", f"/v1/shipments/{awb}", api_key=api_key, awb=awb)
        return self._to_shipment_dto(data, awb)

    def check_pincode(self, api_key: str, pincode: str) -> PincodeCheckDTO:
        data = self._request("GET", f"/v1/pincodes/{pincode}", api_key=api_key)
        valid = bool(data.get("valid", True))
        serviceable = bool(data.get("serviceable", False)) and valid
        reason = None
        if not serviceable:
            reason = "INVALID_PINCODE_FORMAT" if not valid else "PINCODE_NOT_SERVICEABLE"
        return PincodeCheckDTO(
            pincode=str(data.get("pincode", pincode)),
            serviceable=serviceable,
            city=data.get("city"),
            reason=reason,
        )

    def schedule_reattempt(
        self, api_key: str, request: ReattemptRequest, idempotency_key: str
    ) -> TMSOperationResult:
        data = self._request(
            "POST",
            f"/v1/shipments/{request.awb}/reattempt",
            api_key=api_key,
            json_body={
                "date": request.scheduled_date.isoformat(),
                "slot": request.slot,
                "note": request.notes or "",
            },
            idempotency_key=idempotency_key,
            is_write=True,
            awb=request.awb,
        )
        next_attempt = data.get("next_attempt") or {}
        raw_date = next_attempt.get("date")
        return TMSOperationResult(
            operation_ref=f"TMS-{request.awb}-{idempotency_key[-8:].upper()}",
            idempotency_key=idempotency_key,
            awb=str(data.get("awb", request.awb)),
            action="reattempt",
            status="SUCCESS",
            reattempt_date=(
                date.fromisoformat(raw_date) if raw_date else request.scheduled_date
            ),
            reattempt_slot=str(next_attempt.get("slot") or request.slot),
        )

    def update_address(
        self, api_key: str, request: AddressUpdateRequest, idempotency_key: str
    ) -> TMSOperationResult:
        body: dict[str, Any] = {
            "line1": request.line1,
            "landmark": request.landmark,
            "pincode": request.pincode,
        }
        if request.city:
            body["city"] = request.city
        data = self._request(
            "POST",
            f"/v1/shipments/{request.awb}/address",
            api_key=api_key,
            json_body=body,
            idempotency_key=idempotency_key,
            is_write=True,
            awb=request.awb,
        )
        addr = data.get("address") or {}
        return TMSOperationResult(
            operation_ref=f"TMS-{request.awb}-{idempotency_key[-8:].upper()}",
            idempotency_key=idempotency_key,
            awb=str(data.get("awb", request.awb)),
            action="address_update",
            status="SUCCESS",
            updated_pincode=str(addr.get("pincode", request.pincode)),
        )

    def create_payment_link(
        self, api_key: str, request: PaymentLinkRequest, idempotency_key: str
    ) -> TMSOperationResult:
        data = self._request(
            "POST",
            f"/v1/shipments/{request.awb}/payment-mode",
            api_key=api_key,
            json_body={"mode": "prepaid"},
            idempotency_key=idempotency_key,
            is_write=True,
            awb=request.awb,
        )
        link = data.get("payment_link") or data.get("payment_link_url")
        return TMSOperationResult(
            operation_ref=f"TMS-{request.awb}-{idempotency_key[-8:].upper()}",
            idempotency_key=idempotency_key,
            awb=str(data.get("awb", request.awb)),
            action="prepaid",
            status="SUCCESS",
            payment_link_url=str(link) if link else None,
        )

    def mark_rto(
        self, api_key: str, request: RTORequest, idempotency_key: str
    ) -> TMSOperationResult:
        data = self._request(
            "POST",
            f"/v1/shipments/{request.awb}/rto",
            api_key=api_key,
            json_body={"reason": request.reason},
            idempotency_key=idempotency_key,
            is_write=True,
            awb=request.awb,
        )
        return TMSOperationResult(
            operation_ref=f"TMS-{request.awb}-{idempotency_key[-8:].upper()}",
            idempotency_key=idempotency_key,
            awb=str(data.get("awb", request.awb)),
            action="rto",
            status="SUCCESS",
        )

    def opt_out(
        self, api_key: str, request: OptOutRequest, idempotency_key: str
    ) -> TMSOperationResult:
        data = self._request(
            "POST",
            f"/v1/shipments/{request.awb}/opt-out",
            api_key=api_key,
            json_body={},
            idempotency_key=idempotency_key,
            is_write=True,
            awb=request.awb,
        )
        return TMSOperationResult(
            operation_ref=f"TMS-{request.awb}-{idempotency_key[-8:].upper()}",
            idempotency_key=idempotency_key,
            awb=str(data.get("awb", request.awb)),
            action="opt_out",
            status="SUCCESS",
        )

    def register_webhook(self, api_key: str, webhook_url: str) -> dict[str, Any]:
        """Register webhook URL with TMS (`POST /v1/webhooks`)."""
        return self._request(
            "POST",
            "/v1/webhooks",
            api_key=api_key,
            json_body={"url": webhook_url},
            is_write=True,
        )
