# Dellivery NDR Rescue — Architecture (Phase 1 Foundation)

## Overview
Dellivery NDR Rescue separates **LLM interpretation** from **deterministic workflow rules** and **transactional TMS execution**.

```text
+-------------------+      +-----------------------+      +-------------------+
| Operations / Eval | ---> | FastAPI Application   | ---> | PostgreSQL 18     |
| API Consumers     |      | (app/main.py)         |      | (Primary Store &  |
+-------------------+      +-----------+-----------+      |  Durable Ledger)  |
                                       |                  +-------------------+
                                       v
                           +-----------------------+      +-------------------+
                           | ReliableTMSService    | ---> | Redis             |
                           | (Retries, Ledger,     |      | (Rate Limiter &   |
                           |  Reconciliation)      |      |  Worker Coord.)   |
                           +-----------+-----------+      +-------------------+
                                       |
                                       v
                           +-----------------------+
                           | TMSAdapter Interface  |
                           +-----+-----------+-----+
                                 |           |
                    TMS_MODE=mock|           |TMS_MODE=real
                                 v           v
                       MockTMSClient     RealTMSClient
                   (2,000-event seed,   (Pending live TMS
                    fault injection)     OpenAPI contract)
```

## Module Boundaries
- **`app/core/`**: Settings (`pydantic-settings`), `Asia/Kolkata` injectable `Clock`, PII masking/redaction & log filter, and PostgreSQL SQLAlchemy 2.0 session management.
- **`app/models/`**: PostgreSQL ORM schema (`brand_configs`, `shipments`, `ndr_events`, `conversations`, `messages`, `tms_operations`, `shipment_timeline`, `audit_logs`) with a partial unique index (`uq_tms_ops_no_duplicate_active`) preventing duplicate active/verified TMS operations.
- **`app/integrations/tms/`**:
  - `TMSAdapter` abstract interface and typed DTOs.
  - `MockTMSClient` seeded from `delivery_pack_v1/ndr_events.jsonl` with 50/page pagination, 30 req/min/key rate limiting, intermittent HTTP 500s, dropped webhooks, `Idempotency-Key` dedupe, duplicate-booking rejection, lost-write simulation, and delivery outcome simulation.
  - `RealTMSClient` unimplemented guard until live TMS docs are available.
  - `InMemoryRateLimiter` and `RedisRateLimiter` keyed by SHA-256 hashed API keys.
- **`app/integrations/llm/`**: `LLMProvider` abstraction with `MockLLMProvider` (offline) and `GeminiLLMProvider` (Pydantic-validated JSON extraction + PII scrubbing).
- **`app/services/tms_service.py`**: `ReliableTMSService` implementing paginated NDR ingestion, bounded exponential backoff + jitter retries, durable `tms_operations` ledgering, and authoritative shipment-state reconciliation on ambiguous writes.
