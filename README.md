# Dellivery NDR Rescue

Intelligent, multilingual COD Non-Delivery Report (NDR) recovery platform with deterministic workflow orchestration, idempotent TMS write-back reconciliation, background workers, and a live Operations Console.

## Live Demo & Hackathon Reviewer Access

- **Live Operations Console:** https://dellivery-ndr-rescue-two.vercel.app

Reviewers can access the live Operations Console using either option below (without needing the private admin `OPS_API_TOKEN`):

1. **1-Click Sign-In (Fastest):** Click **"Continue as Reviewer (Demo Mode)"** on the sign-in page to start a cookie-backed session as `reviewer.ops`.
2. **Manual Login Form:**
   - **Operator ID:** `reviewer.ops` *(or any reviewer identifier recorded on audit trails)*
   - **Operations Bearer Token (Password):** `dellivery-reviewer-2026` *(dedicated revocable hackathon demo token configured via `OPS_REVIEWER_TOKEN`; admin `OPS_API_TOKEN` stays private)*

### Reviewer Mode Permissions & Blocked Access

- **Enabled:** View Overview KPIs & cost accounting, Shipments (search, filters, timelines, TMS operations), Conversations (multilingual histories, **Human Takeover**, **Manual Reply**, **Release**), Pilot Analytics, and Workers & System Health.
- **Explicitly Blocked (`403 Forbidden`):** **`Sync & Outreach Now`** (`POST /api/ops/workers/run-once`) and **`POST /api/ops/outreach/run`** are intentionally blocked in Reviewer Demo Mode (both in the UI and enforced server-side) to protect live Gemini/OpenAI LLM quota from unauthenticated or public abuse. Scheduled polling and TMS webhook ingestion keep live records updated independently.

## Prerequisites

- **Python:** 3.12 (`uv` package manager)
- **Node.js:** 20+ / 22 (`npm`)
- **Databases (local via Homebrew or Docker Compose):** PostgreSQL 16/18 and Redis 7+

## Environment Setup

Copy the root and frontend example environment files (never commit real secrets):

```bash
cp .env.example .env
cp frontend/.env.example frontend/.env
```

### Key Backend Environment Variables (`.env`)
- `DATABASE_URL`: PostgreSQL SQLAlchemy connection string
- `TEST_DATABASE_URL`: Isolated PostgreSQL database for `pytest`
- `REDIS_URL`: Redis URL for rate limiting
- `TMS_MODE`: `mock` (uses `MockTMSClient` seeded from `delivery_pack_v1/ndr_events.jsonl`)
- `LLM_MODE`: `mock` (offline deterministic parser) or `gemini` (requires `GEMINI_API_KEY`)
- `ENABLE_EVAL_API`: `false` by default (`true` enables `/api/eval/*`)
- `OPS_API_TOKEN`: Shared pilot Bearer token for `/api/ops/*`
- `ENABLE_REVIEWER_DEMO`: Enables 1-click Hackathon Reviewer Demo sign-in (`false` by default)
- `OPS_REVIEWER_TOKEN`: Optional dedicated revocable reviewer passcode (logs in with restricted `reviewer` role)
- `REVIEWER_OPERATOR_ID`: Operator ID assigned to 1-click reviewer sessions (default `reviewer.ops`)

### Key Frontend Environment Variables (`frontend/.env`)
- `VITE_API_BASE_URL`: Leave empty in local development to use Vite's `/api` and `/health` proxy (`http://127.0.0.1:8000`). Set to the backend origin in cross-origin deployments.
- `VITE_POLL_INTERVAL_MS`: Dashboard refresh interval in milliseconds (default `30000`).
- `VITE_DEV_OPS_TOKEN`: Optional local-development-only prefill for the Operations Console sign-in form. **Never** set or commit production tokens here.

## Backend Setup & Commands

```bash
cd backend
uv sync --python 3.12
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

To run the background worker loop (polling, reminders, ambiguous-write reconciliation):

```bash
cd backend
uv run python -m app.workers.runner
```

Backend lint & tests:

```bash
cd backend
uv run ruff check app tests
uv run pytest -v
```

## Frontend Setup & Commands (Operations Console)

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite proxies `/api/*` and `/health` directly to `http://127.0.0.1:8000`.

### Local Authentication Setup
1. Ensure `OPS_API_TOKEN` is configured in `.env` (for example `local-dev-ops-token`).
2. In the Operations Console sign-in screen, enter your **Operator ID** (used in audit logs) and the matching **Operations Bearer Token**.
3. Credentials are stored strictly in browser memory (`AuthProvider` React state) and are never persisted to `localStorage` or `sessionStorage`. Refreshing the tab clears the session.

### Frontend Lint, Tests, and Production Build

```bash
cd frontend
npm run lint
npm test
npm run build
```

## Deployment Notes (CORS & Production Auth)
- **Cross-Origin Deployment:** Local development uses Vite's dev proxy, so backend CORS middleware is not enabled by default. When hosting the built `frontend/dist` bundle on a separate origin from FastAPI, configure `CORSMiddleware` in `backend/app/main.py` with an explicit `CORS_ORIGINS` allowlist.
- **Pilot Auth Limitation:** `/api/ops/*` currently uses a shared static Bearer token (`OPS_API_TOKEN`). For production rollout, replace this with an identity-provider-backed session exchange (`HttpOnly`, `Secure`, `SameSite=Lax` cookie or short-lived scoped JWT per operator).
