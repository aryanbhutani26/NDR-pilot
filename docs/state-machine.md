# Dellivery NDR Rescue — Conversation State Machine

## States

| State | Terminal? | Description |
|---|---|---|
| `INIT` | No | Conversation record created before initial outreach |
| `CONTACTED` | No | Initial reason-specific message sent to customer |
| `INTENT_DETECTED` | No | Customer intent classified from reply |
| `COLLECTING_INFO` | No | Gathering missing slot, date, or address fields |
| `VALIDATING` | No | Running deterministic date/Sunday or TMS pincode checks |
| `AWAITING_CONFIRMATION` | No | Summarized proposed action; awaiting explicit confirmation |
| `EXECUTING` | No | Executing idempotent TMS mutation via `ReliableTMSService` |
| `RESOLVED` | Yes | TMS write verified; customer informed of verified outcome |
| `HUMAN_REVIEW` | Manual | Escalated to ops desk or human operator took over (`human_takeover=True`) |
| `CLOSED` | Yes | Politely closed after customer abuse/hostility (no TMS write-back) |
| `OPTED_OUT` | Yes | Customer sent STOP; TMS opt-out verified; future outreach suppressed |
| `ACTION_FAILED` | Manual | Non-recoverable TMS validation/execution error; escalated for ops |

## Core Invariants
1. **Human Takeover Precedence:** Whenever `human_takeover=True` or `state=HUMAN_REVIEW`, automated agent replies and TMS executions are strictly suppressed.
2. **Pre-LLM Safety Gate:** `STOP` / opt-out and abuse triggers are evaluated deterministically before any LLM invocation.
3. **Deterministic Validation:** Reattempt dates (`[today, today+3]` in `Asia/Kolkata`, excluding Sundays), slots (`morning|afternoon|evening`), and pincode serviceability (`TMSAdapter.check_pincode`) are validated deterministically—never trusted from raw LLM output.
4. **Confirmation Gate:** Every transactional TMS mutation (`reattempt`, `address_update`, `prepaid`, `rto`) requires explicit customer confirmation in `AWAITING_CONFIRMATION` before execution.
5. **Verified-Before-Confirm:** Customer-facing resolution confirmations are emitted only after `ReliableTMSService` returns `verified=True`. Ambiguous or failed writes transition to `HUMAN_REVIEW` or `ACTION_FAILED`.
6. **One-Reminder Limit:** On non-response, at most **one** reminder (`reminder_count == 0 -> 1`) is sent; subsequent timeout hands the conversation to `HUMAN_REVIEW`.

