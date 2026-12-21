# Dellivery NDR Rescue — G1 Evaluation Harness

Reproducible, privacy-safe evaluation harness for the 300 labeled multilingual conversations in `delivery_pack_v1/sample_conversations.jsonl`.

## Isolation & Privacy Guarantees

- **Isolated database:** Defaults to `EVAL_DATABASE_URL` (`postgresql+psycopg://aryan@localhost:5432/dellivery_ndr_eval`) and explicitly refuses `dellivery_ndr` so the 2,000-record pilot DB is never mutated or contaminated.
- **Synthetic evaluation shipments:** Conversations replay against synthetic AWBs (`DLVEVAL-<conversation_id>`), synthetic test phone numbers (`9000xxxxxx`), and generic customer labels rather than real customer PII.
- **Deterministic FrozenClock:** Anchored to Monday, `2026-12-21T10:00:00+05:30` (`Asia/Kolkata`) so relative dates (`day_offset: 1, 2`) and Sunday checks are 100% repeatable.
- **PII-redacted reports:** Every JSON and Markdown report passes recursive redaction and a strict leak scanner before writing timestamped, non-overwriting files into `evaluation/reports/`.

## Usage

From `NDR-pilot/`:

```bash
# Offline deterministic baseline (all 300 conversations)
uv --project backend run python -m evaluation.run_eval --provider mock

# Debug a specific action or single conversation without changing defaults
uv --project backend run python -m evaluation.run_eval --provider mock --action address_update
uv --project backend run python -m evaluation.run_eval --provider mock --conversation-id CONV055

# Opt-in live Gemini evaluation (requires GEMINI_API_KEY)
GEMINI_API_KEY=... uv --project backend run python -m evaluation.run_eval --provider gemini
```

## Rescue Metric Distinction

- **Scheduled reattempts** (`TMS_OP_VERIFIED` for `SCHEDULE_REATTEMPT`) and **verified TMS writes** are operational actions, **not** delivered rescues.
- **`verified_delivery_outcomes`** requires explicit `DELIVERED_RESCUED` confirmation.
- **`simulated_delivery_outcomes`** (when `--simulate-deliveries` is enabled) is explicitly labeled **SIMULATED** and never mixed into verified rescue totals.
