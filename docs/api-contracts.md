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
All `/api/ops/*` routes require `Authorization: Bearer <OPS_API_TOKEN>` (`401 Unauthorized` otherwise). Raw phone numbers are never returned (`customer_phone_masked` only).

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
