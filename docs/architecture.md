# Dellivery NDR Rescue — Architecture & Deployment

## Overview

Dellivery NDR Rescue separates **multilingual LLM interpretation** from **deterministic workflow rules**, **safety compliance gates**, and **idempotent TMS execution**.

```mermaid
flowchart LR
    Cust["Customer (WhatsApp / Eval Hook)"] -->|"Inbound Msg"| Safety["M6 Pre-LLM Safety Gate (STOP / Abuse / Privacy / Injection)"]
    Safety -->|"Safe Text (PII Redacted)"| LLM["LLM Fallback Chain (Gemini -> OpenAI -> Mock + Circuit Breakers)"]
    LLM -->|"Structured JSON (Pydantic)"| Policy["Deterministic Policy Engine + G2 Brand Snapshot"]
    Policy -->|"Validated & Customer Confirmed"| TMSService["ReliableTMSService (Ledger + Retries + Reconciliation)"]
    TMSService -->|"TMS_MODE=mock"| MockTMS["MockTMSClient (2,000-NDR Seed + Fault Sim)"]
    TMSService -->|"TMS_MODE=real"| RealTMS["RealTMSClient (CloudFront Live Sandbox)"]
    Policy --> PG[("PostgreSQL 18 (Ledger, Timeline, BrandConfigs)")]
    TMSService --> PG
    TMSService --> Redis[("Redis (Hashed Rate Limiter)")]
    Ops["Operations Staff (React Ops Console)"] -->|"Bearer Auth"| API["FastAPI (/api/ops/*)"]
    API --> PG
    Workers["Background Workers (Poller, Reminder, Reconciler)"] --> TMSService
    Workers --> PG
```

## Runtime & Deployment Topology

```mermaid
flowchart TD
    Browser["Operator Browser (http://127.0.0.1:5173)"] -->|"Vite Dev Proxy (/api, /health)"| FastAPI["FastAPI Backend (uvicorn :8000)"]
    FastAPI --> DB[("PostgreSQL 18 :5432")]
    FastAPI --> Cache[("Redis 7 :6379")]
    FastAPI -->|"HTTPS Bearer + Idempotency-Key"| CloudFront["Dellivery TMS Sandbox (CloudFront)"]
    FastAPI -->|"HTTPS JSON Schema + Retries"| Gemini["Gemini API (gemini-3.5-flash-lite)"]
    FastAPI -->|"Automatic Circuit-Breaker Failover"| OpenAI["OpenAI API (gpt-4o-mini)"]
    FastAPI -->|"Terminal Offline Fallback"| MockLLM["MockLLMProvider (Deterministic)"]
    WorkerProc["Worker Runner (python -m app.workers.runner)"] --> DB
    WorkerProc --> Cache
    WorkerProc --> CloudFront
```

## Module Boundaries

- **`backend/app/core/`**: Centralized `pydantic-settings` configuration (`config.py`), injectable `Asia/Kolkata` `Clock` (`clock.py`), PII masking/secret scrubbing across logs & exceptions (`pii.py`, `logging.py`), and PostgreSQL SQLAlchemy 2.0 session management (`database.py`).
- **`backend/app/models/`**: PostgreSQL schema (`brand_configs`, `shipments`, `ndr_events`, `conversations`, `messages`, `tms_operations`, `shipment_timeline`, `audit_logs`, `polling_checkpoints`) with database-enforced invariants (`ck_conversations_max_one_reminder`, partial unique active-op index `uq_tms_ops_no_duplicate_active`).
- **`backend/app/integrations/tms/`**:
  - `TMSAdapter` abstract interface and typed DTOs (`base.py`).
  - `MockTMSClient` (`mock_client.py`): seeded from `delivery_pack_v1/ndr_events.jsonl` (2,000 events), 50/page pagination, 30 req/min rate limit, fault injection (`500`, dropped webhooks, lost responses), `Idempotency-Key` dedupe, and pincode validation.
  - `RealTMSClient` (`real_client.py`): live REST adapter for `https://d2fx6o52qv8n2b.cloudfront.net` (`/v1/ndr`, `/v1/shipments/{awb}`, `/v1/shipments/{awb}/reattempt|address|payment-mode|rto|opt-out`, `/v1/pincodes/{pincode}`, `/v1/webhooks`) with `429 + Retry-After`, `5xx`, and `ReadTimeout` → `TMSAmbiguousWriteError` reconciliation.
  - `InMemoryRateLimiter` and `RedisRateLimiter` keyed by SHA-256 hashed API keys (`rate_limiter.py`).
- **`backend/app/integrations/llm/`**:
  - `GeminiLLMProvider` (`gemini_provider.py`), `OpenAILLMProvider` (`openai_provider.py`), `MockLLMProvider` (`mock_provider.py`), and `FallbackChainLLMProvider` with per-provider `CircuitBreaker` (`fallback.py`).
- **`backend/app/agent/` & `backend/app/services/`**:
  - Pre-LLM safety screening (`safety.py`), multilingual response templates (`templates.py`), reason-specific deterministic workflows (`workflows.py`), idempotent G2 brand policy resolution & snapshot persistence (`brand_config.py`), `ConversationService` (`conversation_service.py`), and transactional `ReliableTMSService` (`tms_service.py`).
- **`backend/app/workers/`**: Lease-locked `NdrPollingWorker`, transactional `ReminderWorker` (1-reminder max + opt-out/takeover recheck), and `ReconciliationWorker` for `AMBIGUOUS` TMS writes.
- **`frontend/`**: React + Vite + TypeScript + Tailwind + TanStack Query + Recharts Operations Console (Overview, Shipments, Conversations with Human Takeover/Release/Reply, Analytics, Workers Health).
- **`evaluation/`**: Reproducible isolated G1 evaluation harness across the 300 labeled conversations (`dataset.py`, `assertions.py`, `metrics.py`, `report.py`, `run_eval.py`).
- **`app/integrations/messaging/`**: `WhatsAppProvider` abstraction separating local persistence (`DatabaseOnlyWhatsAppProvider`, default when no live BSP credentials exist) from simulated/real BSP acceptance vs delivery receipts (`MockWhatsAppProvider`).
  - *Provider limitation*: No live WhatsApp Business API vendor endpoint/credentials exist in the project yet; `db_only` mode accurately marks initial messages `delivery_status="DB_ONLY"` (`accepted=False`, `delivered=False`) rather than fabricating WhatsApp delivery.
- **`app/services/outreach_service.py` & `app/workers/outreach_worker.py`**: Durable outbox (`OutreachJob`), `CustomerOptOut` global phone-hash suppression, idempotent `Conversation` constraint (`uq_conversations_non_eval_ndr_event`), crash-safe lease recovery (`IN_FLIGHT` expiry lookup), ambiguous timeout reconciliation (`AMBIGUOUS`), and dry-run/controlled dispatch.
- **`app/services/batch_processor.py` & `GeminiLLMProvider`**: Rate-limit (`429`/`RESOURCE_EXHAUSTED`) reset waiting and chunked 20-item sequential batch execution so all N ingested items complete in bounded batches without silently dropping on quota limits.
