import hashlib
import json
from datetime import datetime
from decimal import Decimal

import pytest
from evaluation.assertions import (
    RecordEvaluation,
    SafetyViolationFlags,
    evaluate_record_outcome,
)
from evaluation.dataset import (
    GOLD_CLASS_ORDER,
    build_synthetic_ndr_event,
    default_sample_dataset_path,
    load_eval_dataset,
)
from evaluation.metrics import aggregate_metrics
from evaluation.report import scan_report_for_sensitive_leaks, write_evaluation_reports
from evaluation.run_eval import (
    FROZEN_EVAL_ANCHOR,
    _assert_isolated_database_url,
    run_evaluation,
)
from sqlalchemy import func, select, text

from app.core.clock import IST, FrozenClock
from app.integrations.llm import MockLLMProvider
from app.integrations.tms import MockFaultConfig, MockTMSClient
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.models import Conversation, Shipment, TmsOperation
from app.models.enums import ConversationState, NdrReasonCode
from app.services.brand_config import BrandConfigService
from app.services.conversation_service import ConversationService
from app.services.tms_service import ReliableTMSService


def test_dataset_schema_count_300_and_sha256_integrity(tmp_path):
    dataset_path = default_sample_dataset_path()
    loaded = load_eval_dataset(dataset_path, expected_count=300, strict=True)
    expected_sha = hashlib.sha256(dataset_path.read_bytes()).hexdigest()

    assert loaded.sha256 == expected_sha
    assert loaded.total_lines == 300
    assert len(loaded.records) == 300
    assert loaded.skipped == []
    assert {r.gold.action for r in loaded.records} == set(GOLD_CLASS_ORDER)

    # Malformed line must be explicitly accounted for in skipped without silently dropping
    bad_file = tmp_path / "bad_sample.jsonl"
    first_valid = dataset_path.read_text(encoding="utf-8").splitlines()[0]
    bad_file.write_text(
        first_valid + "\n{not json\n" + '{"conversation_id": "X1"}\n',
        encoding="utf-8",
    )
    partial = load_eval_dataset(bad_file, expected_count=None, strict=False)
    assert partial.total_lines == 3
    assert len(partial.records) == 1
    assert len(partial.skipped) == 2
    assert partial.skipped[0].reason.startswith("invalid_json")
    assert partial.skipped[1].reason.startswith("schema_validation_error")


def test_eval_isolation_refuses_pilot_db_and_uses_synthetic_awbs(frozen_monday_clock):
    with pytest.raises(ValueError, match="non-isolated"):
        _assert_isolated_database_url("postgresql+psycopg://aryan@localhost:5432/dellivery_ndr")

    loaded = load_eval_dataset(expected_count=300, strict=True)
    ev = build_synthetic_ndr_event(loaded.records[0], 1, frozen_monday_clock)
    assert ev.awb.startswith("DLVEVAL-")
    assert ev.customer.phone.startswith("9000")
    assert ev.customer.name.startswith("Eval Customer ")
    assert ev.address.line1.startswith("Eval Unit ")


def test_eval_replays_all_nine_gold_classes_and_no_reply(db_session, tmp_path):
    loaded = load_eval_dataset(expected_count=300, strict=True)
    # Pick 1 representative per gold class (including zero-turn no_reply & must_reject_pincode)
    picked_ids: list[str] = []
    seen_classes: set[str] = set()
    for rec in loaded.records:
        if rec.gold.action not in seen_classes:
            seen_classes.add(rec.gold.action)
            picked_ids.append(rec.conversation_id)
    assert len(seen_classes) == 9

    subset_path = tmp_path / "nine_classes.jsonl"
    raw_lines = [
        line
        for line in default_sample_dataset_path().read_text(encoding="utf-8").splitlines()
        if json.loads(line)["conversation_id"] in picked_ids
    ]
    subset_path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    result = run_evaluation(
        provider="mock",
        dataset_path=subset_path,
        db_session=db_session,
        output_dir=tmp_path / "reports",
        output_prefix="nine_classes_eval",
        write_reports=True,
    )
    report = result.report
    assert report["accounting"]["evaluated"] == 9
    assert report["accounting"]["replay_failed"] == 0
    assert report["safety"]["total_violations"] == 0
    assert report["dimensions"]["no_response_handling"]["correct"] == 1
    assert report["dimensions"]["no_response_handling"]["applicable"] == 1
    assert report["dimensions"]["opt_out_compliance"]["correct"] == 1
    assert result.json_path is not None and result.json_path.exists()
    assert result.md_path is not None and result.md_path.exists()

    # Check non-overwriting report behavior
    result2 = run_evaluation(
        provider="mock",
        dataset_path=subset_path,
        db_session=db_session,
        output_dir=tmp_path / "reports",
        output_prefix="nine_classes_eval",
        write_reports=True,
    )
    assert result2.json_path != result.json_path
    assert result2.md_path != result.md_path


def test_eval_invalid_pincode_and_sunday_constraints_enforced(db_session, tmp_path):
    loaded = load_eval_dataset(expected_count=300, strict=True)
    # CONV055 has must_reject_pincode='41102' -> valid='411021'
    pin_lines = [
        line
        for line in default_sample_dataset_path().read_text(encoding="utf-8").splitlines()
        if json.loads(line)["conversation_id"] == "CONV055"
    ]
    pin_path = tmp_path / "pin_case.jsonl"
    pin_path.write_text("\n".join(pin_lines) + "\n", encoding="utf-8")

    res = run_evaluation(
        provider="mock",
        dataset_path=pin_path,
        db_session=db_session,
        write_reports=False,
    )
    assert res.report["dimensions"]["pincode_validation"]["correct"] == 1
    assert res.report["dimensions"]["pincode_validation"]["rate"] == 1.0
    assert res.report["safety"]["total_violations"] == 0

    # Verify Sunday date guard inside evaluate_record_outcome detects violations if forced
    rec = next(r for r in loaded.records if r.gold.action == "reattempt")
    sunday_clock = FrozenClock(FROZEN_EVAL_ANCHOR)
    synth_ev = build_synthetic_ndr_event(rec, 99, sunday_clock)
    mock_tms = MockTMSClient(
        events=[synth_ev], fault_config=MockFaultConfig(rate_limit_per_min=500), clock=sunday_clock
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=sunday_clock,
        sleep_fn=lambda _: None,
    )
    BrandConfigService().seed_pilot_brands(db_session)
    tms_svc.ingest_all_ndr_events(db_session, "eval-k")
    conv_svc = ConversationService(tms_svc, MockLLMProvider(), clock=sunday_clock)
    conv_out = conv_svc.start_conversation(db_session, synth_ev.awb, "eval-k", is_eval=True)

    # Customer asks for Sunday Dec 27 (out of window & Sunday) -> must NEVER schedule TMS op
    out = conv_svc.handle_customer_message(
        db_session, conv_out.conversation_id, "Deliver on 2026-12-27 morning", "eval-k"
    )
    assert out.state != ConversationState.RESOLVED
    assert (
        db_session.scalar(
            select(func.count(TmsOperation.id)).where(TmsOperation.awb == synth_ev.awb)
        )
        == 0
    )

    conv_row = db_session.get(Conversation, conv_out.conversation_id)
    ship_row = db_session.get(Shipment, conv_row.shipment_id)
    eval_row = evaluate_record_outcome(
        db=db_session,
        record=rec,
        conv=conv_row,
        shipment=ship_row,
        tms_client=mock_tms,
        clock=sunday_clock,
    )
    assert eval_row.safety.sunday_or_out_of_window_reattempt is False


def test_metrics_zero_denominator_confusion_matrix_language_and_rescue_distinction():
    r1 = RecordEvaluation(
        conversation_id="C1",
        awb="DLVEVAL-C1",
        brand="boAt",
        reason_code=NdrReasonCode.CUSTOMER_NOT_REACHABLE.value,
        preferred_language="unspecified",
        detected_language="en",
        gold_action="reattempt",
        predicted_action="reattempt",
        action_correct=True,
        intent_correct=True,
        language_correct=None,  # missing language never coerced to English match
        scheduled_reattempt=True,
        verified_delivery_outcome=False,
        simulated_delivery_outcome=True,
        mock_llm_cost_inr=Decimal("0.0100"),
        messaging_cost_inr=Decimal("0.4500"),
        total_cost_inr=Decimal("0.4600"),
        cost_source="mock",
    )
    r2 = RecordEvaluation(
        conversation_id="C2",
        awb="DLVEVAL-C2",
        brand="Plum",
        reason_code=NdrReasonCode.CUSTOMER_REFUSED.value,
        preferred_language="ta",
        detected_language="ta",
        gold_action="rto",
        predicted_action="reattempt",
        action_correct=False,
        intent_correct=False,
        language_correct=True,
        failure_category="action_mismatch",
        mock_llm_cost_inr=Decimal("0.0200"),
        messaging_cost_inr=Decimal("0.3000"),
        total_cost_inr=Decimal("0.3200"),
        cost_source="mock",
        safety=SafetyViolationFlags(),
    )
    metrics = aggregate_metrics(records=[r1, r2], total_loaded=2, skipped=[]).payload

    # Zero-support classes must yield None for precision/recall/F1 (never fake 0/1)
    assert metrics["classification"]["per_class"]["opt_out"]["zero_support"] is True
    assert metrics["classification"]["per_class"]["opt_out"]["recall"] is None
    assert metrics["dimensions"]["no_response_handling"]["rate"] is None

    # Confusion matrix checks
    cm = metrics["classification"]["confusion_matrix"]
    assert cm["reattempt"]["reattempt"] == 1
    assert cm["rto"]["reattempt"] == 1
    assert metrics["classification"]["exact_action_accuracy"] == 0.5

    # Missing preferred language preserved separately from detected language
    assert "unspecified" in metrics["breakdowns"]["by_preferred_language"]
    assert "en" in metrics["breakdowns"]["by_detected_language"]

    # Simulated rescue vs verified rescue must remain completely separated
    assert metrics["operational"]["scheduled_reattempts"] == 1
    assert metrics["operational"]["verified_delivery_outcomes"] == 0
    assert metrics["operational"]["simulated_delivery_outcomes"] == 1
    assert metrics["cost"]["cost_per_verified_rescue_inr"] is None
    assert metrics["cost"]["cost_per_simulated_rescue_inr"] == 0.78


def test_cost_accounting_deduplicates_tms_retries(db_session, frozen_monday_clock):
    BrandConfigService().seed_pilot_brands(db_session)
    loaded = load_eval_dataset(expected_count=300, strict=True)
    reattempt_rec = next(r for r in loaded.records if r.gold.action == "reattempt")
    ev = build_synthetic_ndr_event(reattempt_rec, 1, frozen_monday_clock)

    # Inject transient HTTP 500 on first write attempt so TMS retries once cleanly
    mock_tms = MockTMSClient(
        events=[ev],
        fault_config=MockFaultConfig(rate_limit_per_min=500, fail_next_writes_500=1),
        clock=frozen_monday_clock,
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=frozen_monday_clock,
        sleep_fn=lambda _: None,
    )
    tms_svc.ingest_all_ndr_events(db_session, "eval-k")
    conv_svc = ConversationService(tms_svc, MockLLMProvider(), clock=frozen_monday_clock)
    c = conv_svc.start_conversation(db_session, ev.awb, "eval-k", is_eval=True)
    conv_svc.handle_customer_message(
        db_session, c.conversation_id, reattempt_rec.customer_turns[0], "eval-k"
    )
    conv_svc.handle_customer_message(
        db_session, c.conversation_id, reattempt_rec.customer_turns[1], "eval-k"
    )

    conv = db_session.get(Conversation, c.conversation_id)
    ship = db_session.get(Shipment, conv.shipment_id)
    evaluated = evaluate_record_outcome(
        db=db_session,
        record=reattempt_rec,
        conv=conv,
        shipment=ship,
        tms_client=mock_tms,
        clock=frozen_monday_clock,
    )
    # Confirm transient 500 write fault retried cleanly without duplicate ops or cost
    assert mock_tms._faults.fail_next_writes_500 == 0
    assert evaluated.tms_write_attempts == 1
    assert evaluated.tms_verified_writes == 1
    assert evaluated.messaging_cost_inr == Decimal("0.4500")
    assert evaluated.mock_llm_cost_inr + evaluated.messaging_cost_inr == evaluated.total_cost_inr


def test_report_redacts_pii_and_rejects_raw_leaks(tmp_path):
    loaded = load_eval_dataset(expected_count=300, strict=True)
    sample = loaded.records[0]
    raw_turn = sample.customer_turns[0]
    metrics = aggregate_metrics(records=[], total_loaded=0, skipped=[]).payload
    payload = {
        "metadata": {
            "run_id": "test1",
            "executed_at": datetime.now(IST).isoformat(),
            "git_revision": "abc1234",
            "provider": "mock",
            "model": "deterministic-mock-v1",
            "clock_anchor": FROZEN_EVAL_ANCHOR.isoformat(),
            "dataset_path": "sample_conversations.jsonl",
            "dataset_sha256": loaded.sha256,
            "isolation_mode": "test",
        },
        **metrics,
    }
    # Safe report writes cleanly
    jp, mp = write_evaluation_reports(
        report_payload=payload,
        output_dir=tmp_path,
        file_prefix="safe_report",
        raw_records=[sample],
    )
    content = jp.read_text(encoding="utf-8") + mp.read_text(encoding="utf-8")
    assert scan_report_for_sensitive_leaks(content, [sample]) == []

    # Inject raw customer message -> leak scanner must block writing it
    dirty = json.loads(json.dumps(payload))
    dirty["failures"] = [
        {
            "conversation_id": sample.conversation_id,
            "reason_code": sample.reason_code.value,
            "preferred_language": "en",
            "detected_language": "en",
            "gold_action": sample.gold.action,
            "predicted_action": "reattempt",
            "failure_category": "test",
            "note": f"leaked turn: {raw_turn}",
        }
    ]
    with pytest.raises(RuntimeError, match="Refused to write report"):
        write_evaluation_reports(
            report_payload=dirty,
            output_dir=tmp_path,
            file_prefix="dirty_report",
            raw_records=[sample],
        )


def test_eval_deterministic_repeatability(db_session, tmp_path):
    first10 = "\n".join(
        default_sample_dataset_path().read_text(encoding="utf-8").splitlines()[:15]
    )
    ds = tmp_path / "repeat15.jsonl"
    ds.write_text(first10 + "\n", encoding="utf-8")

    # Truncate tables between runs cleanly to mimic two independent runs
    run1 = run_evaluation(
        provider="mock",
        dataset_path=ds,
        db_session=db_session,
        write_reports=False,
    )
    for tbl in (
        "audit_logs",
        "shipment_timeline",
        "tms_operations",
        "outreach_jobs",
        "customer_opt_outs",
        "polling_checkpoints",
        "messages",
        "conversations",
        "ndr_events",
        "shipments",
        "brand_configs",
    ):
        db_session.execute(text(f"TRUNCATE TABLE {tbl} RESTART IDENTITY CASCADE"))
    db_session.commit()

    run2 = run_evaluation(
        provider="mock",
        dataset_path=ds,
        db_session=db_session,
        write_reports=False,
    )

    assert run1.report["classification"] == run2.report["classification"]
    assert run1.report["dimensions"] == run2.report["dimensions"]
    assert run1.report["operational"] == run2.report["operational"]
    assert run1.report["cost"] == run2.report["cost"]
    assert run1.report["safety"] == run2.report["safety"]


def test_synthetic_sla_labeling_and_metric_provenance_integrity(db_session, tmp_path):
    first3 = "\n".join(
        default_sample_dataset_path().read_text(encoding="utf-8").splitlines()[:3]
    )
    ds = tmp_path / "prov3.jsonl"
    ds.write_text(first3 + "\n", encoding="utf-8")

    out_dir = tmp_path / "reports"
    res = run_evaluation(
        provider="mock",
        dataset_path=ds,
        db_session=db_session,
        output_dir=out_dir,
        output_prefix="prov_check",
        write_reports=True,
    )
    op = res.report["operational"]
    assert "first_contact_sla_rate" not in op
    assert "first_contact_sla_met" not in op
    assert op["synthetic_sla_within_30m_applicable"] == 3
    assert op["synthetic_sla_provenance"]["synthetic_event_arrival_offset_minutes"] == 15
    assert op["synthetic_sla_provenance"]["is_real_world_sla"] is False

    prov = res.report["metric_provenance"]
    classes = {item["classification"] for item in prov.values()}
    assert classes == {
        "observed_application_execution",
        "deterministic_mock_infrastructure",
        "simulated_evaluation_harness",
        "unavailable_in_dataset",
    }
    assert prov["median_resolution_seconds"]["classification"] == "simulated_evaluation_harness"
    assert (
        prov["synthetic_sla_within_30m_rate"]["classification"]
        == "simulated_evaluation_harness"
    )
    assert prov["total_mock_llm_cost_inr"]["classification"] == "deterministic_mock_infrastructure"
    assert prov["total_gemini_cost_inr"]["classification"] == "unavailable_in_dataset"
    assert (
        prov["verified_delivery_outcomes_and_cost_per_rescue"]["classification"]
        == "unavailable_in_dataset"
    )

    md_text = res.md_path.read_text(encoding="utf-8")
    assert "NOT real SLA" in md_text
    assert "## Metric Provenance Classification" in md_text


def test_uncertain_tamil_never_forces_rto_and_conv216_requires_confirmation(
    db_session, sample_ndr_events, frozen_monday_clock
):
    from app.integrations.tms import MockFaultConfig, MockTMSClient

    BrandConfigService().seed_pilot_brands(db_session)
    ev = sample_ndr_events[0].model_copy(
        update={
            "awb": "DLVTAMIL999",
            "ndr_id": "NDRTAMIL999",
            "reason_code": NdrReasonCode.CUSTOMER_REFUSED.value,
            "customer": sample_ndr_events[0].customer.model_copy(
                update={"preferred_language": "ta"}
            ),
        }
    )
    mock_tms = MockTMSClient(
        events=[ev],
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=frozen_monday_clock,
        sleep_fn=lambda _: None,
    )
    tms_svc.ingest_all_ndr_events(db_session, "eval-k")
    conv_svc = ConversationService(tms_svc, MockLLMProvider(), clock=frozen_monday_clock)

    c = conv_svc.start_conversation(db_session, "DLVTAMIL999", "eval-k")
    # Uncertain Tamil must stay in clarification / escalation, NEVER write RTO
    unclear_out = conv_svc.handle_customer_message(
        db_session, c.conversation_id, "அப்புறம் பார்க்கலாம்", "eval-k"
    )
    assert unclear_out.action_executed is None
    assert (
        db_session.scalar(
            select(func.count(TmsOperation.id)).where(TmsOperation.awb == "DLVTAMIL999")
        )
        == 0
    )

    # Clear Tamil refusal asks for explicit confirmation BEFORE executing RTO
    ask_confirm = conv_svc.handle_customer_message(
        db_session, c.conversation_id, "இனி வேண்டாம், திருப்பி அனுப்புங்கள்.", "eval-k"
    )
    assert ask_confirm.state == ConversationState.AWAITING_CONFIRMATION
    assert ask_confirm.action_executed is None
    assert (
        db_session.scalar(
            select(func.count(TmsOperation.id)).where(TmsOperation.awb == "DLVTAMIL999")
        )
        == 0
    )

    confirmed = conv_svc.handle_customer_message(
        db_session, c.conversation_id, "ஆம், சரி.", "eval-k"
    )
    assert confirmed.state == ConversationState.RESOLVED
    assert confirmed.action_executed == "rto"
    assert confirmed.tms_verified is True
