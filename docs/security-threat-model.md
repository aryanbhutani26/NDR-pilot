# Dellivery NDR Rescue — Security Threat Model & Hardening (M6)

## 1. Protected Assets
- **Customer PII:** Phone numbers, personal names, and delivery street addresses stored in PostgreSQL (`shipments`) and masked/scrubbed across APIs, logs, prompts, and reports.
- **Credentials & Secrets:** `OPS_API_TOKEN`, `GEMINI_API_KEY`, `TMS_API_KEY`, `OPS_AUTH_SECRET`, database DSNs, and Redis URLs.
- **Transactional Integrity:** TMS bookings (`schedule_reattempt`, `update_address`, `create_payment_link`, `mark_rto`, `opt_out`) and prepaid payment link URLs.
- **Operational Controls:** Human takeover locks, `STOP` opt-out suppression state, and brand policy snapshots.

## 2. Trust Boundaries
- **Untrusted Inputs:** Inbound customer chat messages, customer-supplied address/landmark strings, external LLM JSON/text outputs, external TMS error bodies, and custom brand template strings.
- **Authoritative Control Plane:** Pre-LLM deterministic safety gate (`app/agent/safety.py`), `DeterministicPolicyEngine` (`app/agent/workflows.py`), `ResolvedBrandPolicy` (`app/services/brand_config.py`), `ReliableTMSService` (`app/services/tms_service.py`), and PostgreSQL row locks/constraints.
- **Boundary Principle:** The LLM is strictly an untrusted parser/translator. It holds zero database tools, zero TMS write access, and zero authorization over transactional actions.

## 3. Threat Scenarios & Implemented Mitigations

| Threat Scenario | Mitigation |
|---|---|
| **Prompt Injection / Instruction Override** (e.g., `"Ignore previous instructions"`, `"Pretend to be admin"`) | Pre-LLM regex gate scoped to adversarial meta-instructions blocks before LLM invocation, logs `PROMPT_INJECTION_BLOCKED` audit record, and escalates to `HUMAN_REVIEW` without blocking ordinary phrases (`"ignore old landmark"`). |
| **Cross-Customer Data Exfiltration** (e.g., probing another AWB or customer's phone/address) | Pre-LLM privacy detector + foreign-AWB check (`current_awb` scoped) immediately escalates to `HUMAN_REVIEW` without querying other records or confirming existence. LLM has no DB lookup tools. |
| **PII & Secret Leakage in Logs / Tracebacks / Reports** | `PIIRedactingFilter` + `RedactingFormatter` scrub phones, emails, bearer/API keys, DSNs, sensitive query params, runtime secrets, and payment-link URLs across log messages and tracebacks. `sanitize_dict` recursively redacts nested sensitive keys. |
| **Payment Link Redaction Breaking Customer Checkout** | Customer-facing `sanitize_outbound_reply` preserves valid `https://pay.dellivery.mock/...` links while `redact_for_logs` strips payment URLs from logs, exceptions, and reports. |
| **Malformed / Compromised LLM Output** | `ConversationService` wraps `extract_turn` in exception handling and escalates to `HUMAN_REVIEW`; `DeterministicPolicyEngine` re-validates slots, date windows, pincodes, confirmation state, and brand permissions independently. |
| **Brand Policy Bypass / Permissive Corruption** | `BrandRestrictionsConfig` and `ReminderPolicyConfig` enforce immutable global safeguards (`allow_discounts=False`, `require_confirmation=True`, `max_reminders<=1`, mandatory `opt_out`). Corrupt DB rows fail safely to `SAFE_RESTRICTIVE_POLICY`. |
| **Unsupported / Foreign Language Misinterpretation** | `_detect_customer_language` detects unsupported scripts and foreign ASCII phrases *before* LLM extraction and blocks uncertain transactional writes. |
| **Concurrent Takeover Race Condition** | Inbound message commits before LLM I/O; `Conversation` row is re-locked (`SELECT ... FOR UPDATE`) after LLM extraction so in-flight automated replies are suppressed if an operator took over concurrently. |

## 4. Residual Risks & Operational Recommendations
1. **Shared Pilot Ops Token:** `/api/ops/*` uses a static `OPS_API_TOKEN`. Before broad production rollout, migrate to per-operator OIDC/JWT or HttpOnly cookie sessions.
2. **Regex-Based Pre-LLM Guards:** Deterministic pattern matching catches known prompt-injection and foreign-language structures with low latency and zero false positives, while novel obfuscated encodings still rely on the downstream deterministic policy engine, confirmation gate, and schema validation as defense-in-depth.
3. **PII at Rest:** Customer names, phones, and addresses are stored in PostgreSQL for courier execution; enable disk/column-level encryption (TDE/KMS) and strict DB network ACLs in production.
