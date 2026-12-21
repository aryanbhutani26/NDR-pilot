# Architecture Decision Records

## ADR-001: Python 3.12 Runtime & Pinned `uv` Environment
- **Decision:** Pin Python `>=3.12,<3.13` (`3.12.13`) and lock all 44 dependencies via `uv.lock` in `backend/pyproject.toml`.
- **Rationale:** Python 3.12 provides mature binary wheel compatibility for `psycopg[binary]`, `pydantic-core`, `sqlalchemy`, and `google-genai`.

## ADR-002: PostgreSQL as Single Primary Database (No SQLite Runtime Fallback)
- **Decision:** Use Homebrew PostgreSQL 18 (`dellivery_ndr` / `dellivery_ndr_test`) as the primary database for both development and pytest integration tests, with Docker Compose provided for containerized environments.
- **Rationale:** Preserves PostgreSQL-specific guarantees—including `JSONB` columns and partial unique index `uq_tms_ops_no_duplicate_active` on `tms_operations`—across dev, tests, and deployment.

## ADR-003: Adapter Isolation & Conservative TMS Reconciliation
- **Decision:** Place all TMS reads/writes behind `TMSAdapter`. `RealTMSClient` raises `NotImplementedError` while `MockTMSClient` simulates the legacy constraints. On `TMSAmbiguousWriteError` (lost response), `ReliableTMSService` transitions the ledger row to `AMBIGUOUS` and reconciles via authoritative `get_shipment(awb)` state (plus optional `lookup_operation` if supported by the adapter) without ever generating a second `idempotency_key` or assuming an unconfirmed real reconciliation endpoint exists.

## ADR-004: PII & Secret Protection
- **Decision:** Never persist plaintext `tms_api_key` or raw phone numbers in Redis keys, `tms_operations.request_payload`, or application logs. `PIIRedactingFilter` strips phone numbers, emails, and bearer/API tokens from all log output.
