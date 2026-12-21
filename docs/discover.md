# Dellivery NDR Rescue — Discovery Note

**Engagement:** Five-day Forward Deployed Engineering Pilot  
**Client Stakeholder:** Ritu Malhotra, Head of Last-Mile Operations  
**Operations Team:** 40-person NDR desk, Gurugram

## 1. Problem and Current Workflow

Dellivery manages last-mile delivery for approximately 2,000 D2C brands. Approximately 18% of COD shipments fail on their first delivery attempt.

The current recovery process relies on a 40-person operations desk that manually contacts customers using spreadsheet-based workflows. The team reaches approximately 35% of affected customers, often after the shipment has already been marked for return-to-origin (RTO).

Each RTO costs the brand approximately ₹150–₹200 in two-way freight. High RTO rates are also contributing to brand dissatisfaction and customer churn.

The pilot will introduce an AI-powered, multilingual customer engagement and recovery workflow that contacts customers promptly, resolves eligible delivery issues and records verified outcomes in the Transport Management System (TMS).

## 2. Users and Stakeholders

| User | Responsibility / Need |
|---|---|
| Customers | Resolve delivery failures through familiar, multilingual chat |
| NDR desk agents | Monitor conversations and take over escalated cases |
| Operations head | Monitor recovery performance, RTO reduction and costs |
| TMS engineering | Provide reliable shipment reads, validation and write-back |
| D2C brands | Maintain customer experience and reduce RTO losses |
| Couriers | Receive accurate reattempt instructions in the delivery system |

## 3. Proposed Workflow

1. Ingest NDR events through paginated TMS polling. Webhooks may supplement polling but will not be the sole source of truth.
2. Deduplicate events and prioritize eligible shipments for outreach within 30 minutes.
3. Start a reason-specific conversation in the customer's preferred or detected language.
4. Collect and validate the required information: delivery slot, corrected address, landmark, pincode or prepaid preference.
5. Obtain explicit customer confirmation before executing a transactional action.
6. Perform the appropriate TMS update with idempotency protection.
7. Verify the resulting shipment state and record a complete event timeline.
8. Escalate unresolved conversations, including cases receiving no reply after one reminder, to the operations desk.

## 4. Success Metrics

| Metric | Baseline | Pilot target |
|---|---:|---:|
| RTO rate on pilot brands | 31% | Below 24% |
| Reattempt success | To establish | Above 70% |
| Median resolution time | To establish | Below 2 hours |
| Customer reach rate | 35% | Improve over baseline |
| Initial customer outreach | Manual / delayed | Within 30 minutes |
| Cost per rescued shipment | To establish | Target ₹10 or less |

A rescued shipment must mean a subsequently successful delivery, not merely a scheduled reattempt. Reattempt scheduling and actual delivery success will be measured separately.

## 5. Pilot Scope

**In scope**
- Multilingual chat in English, Hindi, Hinglish and Tamil.
- Reason-specific recovery conversations.
- Delivery reattempt scheduling for today through three days ahead, excluding Sundays.
- Morning, afternoon and evening delivery slots.
- Address correction with house number, landmark and TMS pincode serviceability validation.
- COD-to-prepaid conversion using a TMS-generated payment link.
- Customer refusal and RTO confirmation.
- STOP-based opt-out and suppression of future outreach.
- One reminder followed by operations handover.
- Shipment timelines, live operations console and human takeover.
- Evaluation using the 300 labelled sample conversations.

## 6. Out of Scope

- Refund, discount or free-delivery commitments.
- Reattempts outside the permitted date and slot constraints.
- Automated handling of unsupported or unverified delivery actions.
- General-purpose customer support unrelated to shipment recovery.
- Repeated reminders or outreach after opt-out.
- Fully autonomous resolution of ambiguous or high-risk cases.
- Outbound voice automation in the initial mandatory MVP.

## 7. Technical and Operational Risks

| Risk | Mitigation |
|---|---|
| Dropped webhook events | Scheduled paginated polling and deduplication |
| TMS rate limit (30 requests/minute/key) | Shared rate limiter and request budgeting |
| Intermittent HTTP 500s | Bounded retries with exponential backoff and jitter |
| Lost write response | Idempotency-Key and shipment-state reconciliation |
| Duplicate rescheduling | Durable operation ledger and write verification |
| Invalid pincode | TMS serviceability check before address write |
| Incorrect date or slot | Deterministic validation and explicit confirmation |
| PII leakage | Mask sensitive data before LLM prompts and logs |
| Customer opt-out violation | Immediate STOP detection and TMS opt-out |
| Incorrect AI action | Deterministic workflow, action validation and human escalation |
| Abuse or unrelated messages | Polite closure or controlled redirection |

## 8. Pilot Measurement and Rollout

During the first week, establish baseline contact, response, resolution and escalation rates. Monitor TMS write failures, duplicate-action attempts, customer opt-outs, language-wise outcome accuracy and cost per successful rescue.

Run the workflow with close operations oversight before expanding automation. Compare pilot-brand RTO rates against the 31% baseline and track successful second deliveries independently from scheduled reattempts.

**Engineering principle:** The LLM interprets customer intent and generates language-appropriate responses. Deterministic application logic validates business constraints, executes TMS operations and verifies outcomes. Human operators retain control of ambiguous and exceptional cases.