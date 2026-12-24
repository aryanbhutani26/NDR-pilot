# Dellivery NDR Rescue — API Contracts

## 1. Health Check (Public)
- `GET /health`
  - Returns PostgreSQL, Redis, `tms_mode`, `llm_mode`, and `eval_api_enabled` status.

## 2. Mandatory Evaluation APIs (Gated by `ENABLE_EVAL_API=true`)
Disabled by default (`404 Not Found` when `ENABLE_EVAL_API=false`). `tms_api_key` is never logged or persisted in plaintext.

### Start Conversation
- `POST /api/eval/conversations`
- Request:
```json
{
  "awb": "string",
  "tms_api_key": "string"
}
```
- Response (`200 OK`):
```json
{
  "conversation_id": "string",
  "messages": [
    {"text": "string"}
  ]
}
```

### Send Customer Message
- `POST /api/eval/conversations/{id}/messages`
- Request:
```json
{
  "text": "string"
}
```
- Response (`200 OK`):
```json
{
  "messages": [
    {"text": "string"}
  ]
}
```
- Synchronous completion guarantee: returns only after intent extraction, validation, TMS write-back (when confirmed), and verification complete.

## 3. Operations Console APIs (Bearer Auth Required)
All `/api/ops/*` routes require `Authorization: Bearer <OPS_API_TOKEN>` (or valid `ndr_ops_session` `HttpOnly` cookie; `401 Unauthorized` otherwise). Raw phone numbers are never returned (`customer_phone_masked` only).

- `POST /api/ops/auth/session` / `GET /api/ops/auth/session` / `DELETE /api/ops/auth/session`: Exchange `OPS_API_TOKEN` (full `operator` role) or optional `OPS_REVIEWER_TOKEN` (scoped `reviewer` role) for an `HttpOnly` HMAC-signed cookie (`ndr_ops_session`).
- `GET /api/ops/auth/demo` / `POST /api/ops/auth/demo`: Public metadata and 1-click Hackathon Reviewer session endpoint (gated by `ENABLE_REVIEWER_DEMO=true`; mints a `reviewer` cookie without exposing secrets).
- **Reviewer Role Restriction (`403 Forbidden`):** Reviewer sessions can inspect all `/api/ops/*` views and execute Human Takeover / Release / Reply, while batch LLM-spending triggers (`POST /api/ops/workers/run-once` and `POST /api/ops/outreach/run`) are blocked (`403`) unless authenticated with the full `OPS_API_TOKEN`.

> **Deployment Note (CORS & Session Auth):** Local development relies on Vite's `/api` and `/health` proxy (`http://127.0.0.1:8000`). Cross-origin production deployments require configurable `CORSMiddleware` (`CORS_ORIGINS`) and migrating from the shared pilot `OPS_API_TOKEN` to per-operator short-lived session auth (`HttpOnly` cookie / OIDC JWT).

- `GET /api/ops/metrics`: Live PostgreSQL operational KPIs, RTO rate, distinct `reattempt_scheduled_count` vs `rescued_delivered_count`, 30-minute SLA rate, median resolution time, INR cost breakdown (`cost_by_source`: `mock` vs `gemini`), and `cost_threshold_exceeded` alert flag.
- `GET /api/ops/shipments`: Paginated shipment list with filters (`awb`, `reason_code`, `language`, `status`, `brand`, `date_from`, `date_to`, `page`, `page_size`).
- `GET /api/ops/shipments/{awb}`: Shipment summary, TMS operations, append-only timeline, and conversations.
- `POST /api/ops/shipments/{awb}/delivery-outcome`: Record final courier delivery confirmation (`{"delivered": true|false}`).
- `GET /api/ops/conversations`: Paginated conversations filtered by `state`, `language`, `human_takeover`, `awb`, `brand`.
- `GET /api/ops/conversations/{conversation_id}`: Full conversation messages, shipment summary, TMS operations, and timeline.
- `POST /api/ops/conversations/{conversation_id}/takeover`: Pause automated messaging immediately (`{"operator_id": "..."}`).
- `POST /api/ops/conversations/{conversation_id}/release`: Release conversation back to automation (`{"operator_id": "..."}`).
- `POST /api/ops/conversations/{conversation_id}/reply`: Operator manual reply (`{"operator_id": "...", "text": "..."}`).
- `GET /api/ops/operations`: List TMS ledger operations (filterable by `status=AMBIGUOUS|FAILED|...`, `awb`, `operation_type`).
- `GET /api/ops/workers/status`: Polling checkpoint status, ambiguous/failed operation counts, and pending reminder count.

- `POST /api/ops/outreach/run`: Guarded controlled outreach scanner & dispatcher (`dry_run` defaults to `true`, `batch_size` 1..100, optional `brand`, `eligible_only` enforced `true`). Returns counts with zero PII (`candidates_found`, `eligible_candidates`, `ineligible_candidates`, `skipped_by_reason`, `jobs_created`, `already_contacted`, `already_queued`, `stale_superseded_events`, `potential_duplicate_customer_contacts`, `dispatched_count`, `db_only_count`, `provider_accepted_count`, `delivered_count`, `ambiguous_count`, `provider_failures`).
- `GET /api/ops/outreach/jobs`: Lists durable `OutreachJob` outbox rows (`status`, `delivery_status`, `attempt_count`, `provider_name`, `provider_message_id`, `skip_reason`, `last_error`, `accepted_at`, `delivered_at`) without PII.

### Additive Outreach Funnel Fields on `GET /api/ops/metrics`

Existing `OpsMetricsResponse` fields remain unchanged for backward compatibility. The following additive fields separate ingestion, queuing, DB persistence, WhatsApp provider acceptance, delivery receipts, and rescues:

- `ndrs_ingested_count`: Total NDR events persisted locally.
- `eligible_for_outreach_count`: Current eligible uncontacted NDR events evaluated by `OutreachEligibilityService`.
- `outreach_queued_count`: Durable `OutreachJob` rows in `PENDING`, `IN_FLIGHT`, or `AMBIGUOUS`.
- `outreach_attempted_count`: `OutreachJob` rows with `attempt_count >= 1`.
- `whatsapp_accepted_count`: `OutreachJob` rows accepted by a messaging provider (`PROVIDER_ACCEPTED` or `DELIVERED`, never `DISPATCHED_DB_ONLY`).
- `whatsapp_delivered_count`: `OutreachJob` rows with confirmed `DELIVERED` receipt only.
- `db_only_outreach_count`: Local `DB_ONLY` outreach messages/jobs without live WhatsApp BSP dispatch.
