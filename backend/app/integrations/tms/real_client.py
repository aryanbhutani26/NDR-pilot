from app.integrations.tms.base import (
    AddressUpdateRequest,
    OptOutRequest,
    PaginatedNDREvents,
    PaymentLinkRequest,
    PincodeCheckDTO,
    ReattemptRequest,
    RTORequest,
    ShipmentDTO,
    TMSAdapter,
    TMSOperationResult,
)


class RealTMSClient(TMSAdapter):
    """Placeholder for the live Dellivery TMS once sandbox API docs are available.

    Real TMS endpoints, schemas, and reconciliation endpoints are intentionally not
    guessed or invented.
    """

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    def _not_available(self) -> None:
        raise NotImplementedError(
            "Real TMS integration cannot be activated until live TMS OpenAPI/docs "
            "and sandbox hostname are available. Set TMS_MODE=mock."
        )

    def list_ndr_events(
        self, api_key: str, page: int = 1, page_size: int = 50
    ) -> PaginatedNDREvents:
        self._not_available()
        raise AssertionError("Unreachable")

    def get_shipment(self, api_key: str, awb: str) -> ShipmentDTO:
        self._not_available()
        raise AssertionError("Unreachable")

    def check_pincode(self, api_key: str, pincode: str) -> PincodeCheckDTO:
        self._not_available()
        raise AssertionError("Unreachable")

    def schedule_reattempt(
        self, api_key: str, request: ReattemptRequest, idempotency_key: str
    ) -> TMSOperationResult:
        self._not_available()
        raise AssertionError("Unreachable")

    def update_address(
        self, api_key: str, request: AddressUpdateRequest, idempotency_key: str
    ) -> TMSOperationResult:
        self._not_available()
        raise AssertionError("Unreachable")

    def create_payment_link(
        self, api_key: str, request: PaymentLinkRequest, idempotency_key: str
    ) -> TMSOperationResult:
        self._not_available()
        raise AssertionError("Unreachable")

    def mark_rto(
        self, api_key: str, request: RTORequest, idempotency_key: str
    ) -> TMSOperationResult:
        self._not_available()
        raise AssertionError("Unreachable")

    def opt_out(
        self, api_key: str, request: OptOutRequest, idempotency_key: str
    ) -> TMSOperationResult:
        self._not_available()
        raise AssertionError("Unreachable")
