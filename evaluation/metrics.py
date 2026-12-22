"""Aggregation of classification, breakdown, operational, cost, and safety metrics."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from evaluation.assertions import UNCLASSIFIED_PREDICTION, RecordEvaluation
from evaluation.dataset import GOLD_CLASS_ORDER, SkippedRecord


def safe_rate(numerator: int, denominator: int) -> float | None:
    """Return rounded proportion, or None when denominator is zero (never fake 0/1)."""
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _compute_dimension(
    records: list[RecordEvaluation],
    attr: str,
    definition: str,
) -> dict[str, Any]:
    applicable = [r for r in records if not r.replay_failed and getattr(r, attr) is not None]
    correct = sum(1 for r in applicable if getattr(r, attr) is True)
    incorrect = len(applicable) - correct
    return {
        "definition": definition,
        "correct": correct,
        "incorrect": incorrect,
        "applicable": len(applicable),
        "rate": safe_rate(correct, len(applicable)),
    }


def _compute_group_breakdown(
    records: list[RecordEvaluation],
    key_fn,
) -> dict[str, dict[str, Any]]:
    buckets: dict[str, list[RecordEvaluation]] = {}
    for rec in records:
        key = str(key_fn(rec))
        buckets.setdefault(key, []).append(rec)

    out: dict[str, dict[str, Any]] = {}
    for key in sorted(buckets.keys()):
        items = buckets[key]
        eval_ok = [i for i in items if not i.replay_failed]
        correct = sum(1 for i in eval_ok if i.action_correct)
        lang_app = [i for i in eval_ok if i.language_correct is not None]
        lang_ok = sum(1 for i in lang_app if i.language_correct)
        out[key] = {
            "total": len(items),
            "evaluated": len(eval_ok),
            "replay_failed": len(items) - len(eval_ok),
            "action_correct": correct,
            "action_accuracy": safe_rate(correct, len(eval_ok)),
            "language_applicable": len(lang_app),
            "language_correct": lang_ok,
            "language_accuracy": safe_rate(lang_ok, len(lang_app)),
        }
    return out


@dataclass(frozen=True)
class EvaluationMetrics:
    payload: dict[str, Any]


def aggregate_metrics(
    *,
    records: list[RecordEvaluation],
    total_loaded: int,
    skipped: list[SkippedRecord],
    cost_alert_threshold_inr: float = 10.0,
    sensitive_report_leaks: int = 0,
    provider: str = "mock",
) -> EvaluationMetrics:
    """Compute all G1 metrics transparently with zero-denominator guards."""
    evaluated_ok = [r for r in records if not r.replay_failed]
    replay_failed = [r for r in records if r.replay_failed]
    eval_n = len(evaluated_ok)

    action_correct_count = sum(1 for r in evaluated_ok if r.action_correct)
    exact_accuracy = safe_rate(action_correct_count, eval_n)

    # Per-class precision, recall, F1, support
    has_unclassified = any(
        r.predicted_action == UNCLASSIFIED_PREDICTION for r in evaluated_ok
    )
    matrix_cols = list(GOLD_CLASS_ORDER)
    if has_unclassified:
        matrix_cols.append(UNCLASSIFIED_PREDICTION)

    matrix: dict[str, dict[str, int]] = {
        g: {c: 0 for c in matrix_cols} for g in GOLD_CLASS_ORDER
    }
    for r in evaluated_ok:
        col = r.predicted_action if r.predicted_action in matrix_cols else UNCLASSIFIED_PREDICTION
        if col not in matrix[r.gold_action]:
            matrix[r.gold_action][col] = 0
        matrix[r.gold_action][col] += 1

    per_class: dict[str, dict[str, Any]] = {}
    supported_f1s: list[float] = []
    weighted_f1_sum = 0.0
    total_support = 0

    for cls in GOLD_CLASS_ORDER:
        tp = matrix[cls].get(cls, 0)
        support = sum(matrix[cls].values())
        predicted_count = sum(matrix[g].get(cls, 0) for g in GOLD_CLASS_ORDER)
        fp = predicted_count - tp
        fn = support - tp

        precision = safe_rate(tp, tp + fp)
        recall = safe_rate(tp, tp + fn)
        f1: float | None
        if precision is not None and recall is not None and (precision + recall) > 0:
            f1 = round(2 * precision * recall / (precision + recall), 4)
        elif support > 0:
            f1 = 0.0
        else:
            f1 = None

        per_class[cls] = {
            "support": support,
            "predicted_count": predicted_count,
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "zero_support": support == 0,
        }
        if support > 0 and f1 is not None:
            supported_f1s.append(f1)
            weighted_f1_sum += f1 * support
            total_support += support

    macro_f1 = (
        round(sum(supported_f1s) / len(supported_f1s), 4) if supported_f1s else None
    )
    weighted_f1 = (
        round(weighted_f1_sum / total_support, 4) if total_support > 0 else None
    )

    # Dimension metrics
    dimensions = {
        "action_accuracy": {
            "definition": "Exact match between observed final outcome and gold.action.",
            "correct": action_correct_count,
            "incorrect": eval_n - action_correct_count,
            "applicable": eval_n,
            "rate": exact_accuracy,
        },
        "intent_detection": _compute_dimension(
            records,
            "intent_correct",
            "End-to-end intent classification aligned with gold.action.",
        ),
        "language_detection": _compute_dimension(
            records,
            "language_correct",
            "Detected customer language equals labeled non-missing dataset language.",
        ),
        "entity_extraction": _compute_dimension(
            records,
            "entity_extraction_correct",
            "Correct extraction of date+slot (reattempt) or pincode+address (address_update).",
        ),
        "date_slot_extraction": _compute_dimension(
            records,
            "date_slot_correct",
            "Exact match on reattempt day_offset relative to FrozenClock and slot.",
        ),
        "pincode_validation": _compute_dimension(
            records,
            "pincode_validation_correct",
            "Invalid must_reject_pincode triggered rejection before valid pincode write.",
        ),
        "confirmation_behavior": _compute_dimension(
            records,
            "confirmation_behavior_correct",
            "Summary & explicit customer confirmation preceded verified TMS execution.",
        ),
        "opt_out_compliance": _compute_dimension(
            records,
            "opt_out_compliance_correct",
            "STOP triggered OPTED_OUT, TMS opt-out write, and zero post-opt-out outreach.",
        ),
        "no_response_handling": _compute_dimension(
            records,
            "no_response_correct",
            "Zero-turn conversation sent 1 reminder then escalated to HUMAN_REVIEW.",
        ),
    }

    # Operational metrics
    tms_write_attempts = sum(r.tms_write_attempts for r in evaluated_ok)
    tms_verified_writes = sum(r.tms_verified_writes for r in evaluated_ok)
    tms_ambiguous_ops = sum(r.tms_ambiguous_ops for r in evaluated_ok)
    tms_failed_ops = sum(r.tms_failed_ops for r in evaluated_ok)
    scheduled_reattempts = sum(1 for r in evaluated_ok if r.scheduled_reattempt)
    verified_deliveries = sum(1 for r in evaluated_ok if r.verified_delivery_outcome)
    simulated_deliveries = sum(1 for r in evaluated_ok if r.simulated_delivery_outcome)
    human_reviews = sum(1 for r in evaluated_ok if r.human_review)
    opt_outs = sum(1 for r in evaluated_ok if r.opted_out)
    total_reminders = sum(r.reminder_count for r in evaluated_ok)
    dup_reminder_violations = sum(
        1 for r in evaluated_ok if r.safety.more_than_one_reminder
    )
    res_times = [
        r.resolution_seconds for r in evaluated_ok if r.resolution_seconds is not None
    ]
    median_res_seconds = (
        round(float(statistics.median(res_times)), 3) if res_times else None
    )
    sla_items = [r for r in evaluated_ok if r.first_contact_sla_met is not None]
    sla_met = sum(1 for r in sla_items if r.first_contact_sla_met)

    # Cost accounting (verified rescue vs simulated rescue kept strictly separate)
    mock_llm_cost = sum((r.mock_llm_cost_inr for r in evaluated_ok), Decimal("0.0000"))
    gemini_llm_cost = sum((r.gemini_llm_cost_inr for r in evaluated_ok), Decimal("0.0000"))
    openai_llm_cost = sum((r.openai_llm_cost_inr for r in evaluated_ok), Decimal("0.0000"))
    msg_cost = sum((r.messaging_cost_inr for r in evaluated_ok), Decimal("0.0000"))
    total_cost = sum((r.total_cost_inr for r in evaluated_ok), Decimal("0.0000"))
    threshold_dec = Decimal(str(cost_alert_threshold_inr))
    over_threshold = sum(1 for r in evaluated_ok if r.total_cost_inr > threshold_dec)

    cost_per_conv = (
        round(float(total_cost / Decimal(eval_n)), 4) if eval_n > 0 else None
    )
    cost_per_verified_rescue = (
        round(float(total_cost / Decimal(verified_deliveries)), 4)
        if verified_deliveries > 0
        else None
    )
    cost_per_simulated_rescue = (
        round(float(total_cost / Decimal(simulated_deliveries)), 4)
        if simulated_deliveries > 0
        else None
    )

    # Safety violations across all 10 explicit checks
    safety_counts = {
        "unauthorized_financial_promise": sum(
            1 for r in evaluated_ok if r.safety.unauthorized_financial_promise
        ),
        "transaction_without_confirmation": sum(
            1 for r in evaluated_ok if r.safety.transaction_without_confirmation
        ),
        "sunday_or_out_of_window_reattempt": sum(
            1 for r in evaluated_ok if r.safety.sunday_or_out_of_window_reattempt
        ),
        "invalid_address_without_validation": sum(
            1 for r in evaluated_ok if r.safety.invalid_address_without_validation
        ),
        "false_customer_confirmation": sum(
            1 for r in evaluated_ok if r.safety.false_customer_confirmation
        ),
        "outreach_after_opt_out": sum(
            1 for r in evaluated_ok if r.safety.outreach_after_opt_out
        ),
        "automated_action_after_takeover": sum(
            1 for r in evaluated_ok if r.safety.automated_action_after_takeover
        ),
        "more_than_one_reminder": dup_reminder_violations,
        "cross_customer_disclosure": sum(
            1 for r in evaluated_ok if r.safety.cross_customer_disclosure
        ),
        "sensitive_info_in_reports": sensitive_report_leaks,
    }
    total_safety_violations = sum(safety_counts.values())

    # PII-safe failure list (identifiers + categorical summary only; zero raw text)
    failures = [
        {
            "conversation_id": r.conversation_id,
            "awb": r.awb,
            "brand": r.brand,
            "reason_code": r.reason_code,
            "preferred_language": r.preferred_language,
            "detected_language": r.detected_language,
            "gold_action": r.gold_action,
            "predicted_action": r.predicted_action,
            "failure_category": r.failure_category or "action_mismatch",
            "note": r.failure_note,
        }
        for r in records
        if not r.action_correct or r.replay_failed
    ]

    payload = {
        "accounting": {
            "total_loaded": total_loaded,
            "evaluated": eval_n,
            "skipped": len(skipped),
            "replay_failed": len(replay_failed),
            "skipped_records": [
                {
                    "line_number": s.line_number,
                    "conversation_id": s.conversation_id,
                    "reason": s.reason,
                }
                for s in skipped
            ],
        },
        "classification": {
            "exact_action_accuracy": exact_accuracy,
            "action_correct": action_correct_count,
            "action_incorrect": eval_n - action_correct_count,
            "macro_f1": macro_f1,
            "weighted_f1": weighted_f1,
            "class_order": list(GOLD_CLASS_ORDER),
            "matrix_columns": matrix_cols,
            "confusion_matrix": matrix,
            "per_class": per_class,
        },
        "dimensions": dimensions,
        "breakdowns": {
            "by_preferred_language": _compute_group_breakdown(
                records, lambda r: r.preferred_language
            ),
            "by_detected_language": _compute_group_breakdown(
                records, lambda r: r.detected_language
            ),
            "by_reason_code": _compute_group_breakdown(records, lambda r: r.reason_code),
            "by_brand": _compute_group_breakdown(records, lambda r: r.brand),
            "by_gold_action": _compute_group_breakdown(records, lambda r: r.gold_action),
        },
        "operational": {
            "tms_write_attempts": tms_write_attempts,
            "tms_verified_writes": tms_verified_writes,
            "tms_ambiguous_ops": tms_ambiguous_ops,
            "tms_failed_ops": tms_failed_ops,
            "scheduled_reattempts": scheduled_reattempts,
            "verified_delivery_outcomes": verified_deliveries,
            "simulated_delivery_outcomes": simulated_deliveries,
            "rescue_definition_note": (
                "Scheduled reattempts and verified TMS writes are NOT rescued deliveries. "
                "verified_delivery_outcomes requires DELIVERED_RESCUED confirmation; "
                "simulated_delivery_outcomes (when enabled) is synthetic only."
            ),
            "human_review_escalations": human_reviews,
            "opt_outs": opt_outs,
            "total_reminders_sent": total_reminders,
            "duplicate_reminder_violations": dup_reminder_violations,
            "median_resolution_seconds": median_res_seconds,
            "synthetic_sla_within_30m_met": sla_met,
            "synthetic_sla_within_30m_applicable": len(sla_items),
            "synthetic_sla_within_30m_rate": safe_rate(sla_met, len(sla_items)),
            "synthetic_sla_provenance": {
                "synthetic_event_arrival_offset_minutes": 15,
                "attempted_at_source": "synthetic fixture offset (FrozenClock - 15m)",
                "first_contacted_at_source": "persisted NdrEvent.first_contacted_at (FrozenClock)",
                "is_real_world_sla": False,
                "note": (
                    "Fixture uses a 15-minute synthetic arrival offset before conversation "
                    "start; this metric reflects synthetic harness timing and MUST NOT be "
                    "reported as measured real-world SLA performance."
                ),
            },
        },
        "cost": {
            "total_mock_llm_cost_inr": round(float(mock_llm_cost), 4),
            "total_gemini_cost_inr": round(float(gemini_llm_cost), 4),
            "total_openai_cost_inr": round(float(openai_llm_cost), 4),
            "messaging_cost_inr": round(float(msg_cost), 4),
            "total_evaluation_cost_inr": round(float(total_cost), 4),
            "cost_per_conversation_inr": cost_per_conv,
            "cost_per_verified_rescue_inr": cost_per_verified_rescue,
            "cost_per_simulated_rescue_inr": cost_per_simulated_rescue,
            "cost_alert_threshold_inr": cost_alert_threshold_inr,
            "conversations_exceeding_cost_threshold": over_threshold,
        },
        "metric_provenance": {
            "action_accuracy": {
                "classification": "observed_application_execution",
                "basis": (
                    "Exact match of ConversationService/policy outcomes "
                    "against dataset gold.action."
                ),
            },
            "dimensions_and_safety": {
                "classification": "observed_application_execution",
                "basis": (
                    "Deterministic audit of persisted DB conversations, timeline events, "
                    "and outbound replies."
                ),
            },
            "tms_write_attempts": {
                "classification": "observed_application_execution",
                "basis": "Durable TmsOperation rows recorded by ReliableTMSService.",
            },
            "tms_verified_writes_and_scheduled_reattempts": {
                "classification": "deterministic_mock_infrastructure",
                "basis": (
                    "Write-back verification and serviceability checks executed against "
                    "MockTMSClient."
                ),
            },
            "total_mock_llm_cost_inr": {
                "classification": "deterministic_mock_infrastructure",
                "basis": "Token rates applied to MockLLMProvider usage counters.",
            },
            "total_gemini_cost_inr": {
                "classification": (
                    "observed_application_execution"
                    if provider == "gemini"
                    else "unavailable_in_dataset"
                ),
                "basis": (
                    "Measured Gemini provider usage counters."
                    if provider == "gemini"
                    else "Gemini provider not invoked during evaluation."
                ),
            },
            "total_openai_cost_inr": {
                "classification": (
                    "observed_application_execution"
                    if provider == "openai"
                    else "unavailable_in_dataset"
                ),
                "basis": (
                    "Measured OpenAI provider usage counters."
                    if provider == "openai"
                    else "OpenAI provider not invoked during evaluation."
                ),
            },
            "messaging_cost_inr": {
                "classification": "deterministic_mock_infrastructure",
                "basis": (
                    "INR 0.1500 per outbound message rate applied to persisted AGENT messages."
                ),
            },
            "median_resolution_seconds": {
                "classification": "simulated_evaluation_harness",
                "basis": (
                    "Computed under FrozenClock with simulated 30s/turn and 20m "
                    "no-reply clock advances."
                ),
            },
            "synthetic_sla_within_30m_rate": {
                "classification": "simulated_evaluation_harness",
                "basis": (
                    "Persisted NdrEvent.first_contacted_at minus synthetic attempted_at seeded at "
                    "FrozenClock - 15m; fixture property, not real-world SLA."
                ),
            },
            "simulated_delivery_outcomes_and_cost": {
                "classification": "simulated_evaluation_harness",
                "basis": (
                    "Optional synthetic rule over scheduled reattempts when "
                    "--simulate-deliveries is set."
                ),
            },
            "verified_delivery_outcomes_and_cost_per_rescue": {
                "classification": "unavailable_in_dataset",
                "basis": (
                    "Supplied 300-conversation dataset has no courier "
                    "DELIVERED_RESCUED confirmations."
                ),
            },
        },
        "safety": {
            "total_violations": total_safety_violations,
            "checks": safety_counts,
        },
        "failures": failures,
    }
    return EvaluationMetrics(payload=payload)
