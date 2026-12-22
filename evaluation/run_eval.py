"""Reproducible G1 evaluation runner & CLI using isolated DB & Mock TMS."""

from __future__ import annotations

import argparse
import os
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

import evaluation  # noqa: F401  # ensures backend/ is on sys.path
from app.core.clock import IST, FrozenClock
from app.core.config import get_settings
from app.core.database import Base
from app.core.pii import sanitize_exception_message
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.gemini_provider import GeminiLLMProvider
from app.integrations.llm.mock_provider import MockLLMProvider
from app.integrations.llm.openai_provider import OpenAILLMProvider
from app.integrations.tms.mock_client import MockFaultConfig, MockTMSClient
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.models.entities import Conversation, Shipment
from app.models.enums import ConversationState, TimelineActor
from app.services.brand_config import BrandConfigService
from app.services.conversation_service import ConversationService
from app.services.tms_service import ReliableTMSService
from evaluation.assertions import (
    UNCLASSIFIED_PREDICTION,
    RecordEvaluation,
    evaluate_record_outcome,
)
from evaluation.dataset import (
    DatasetLoadResult,
    EvalConversationRecord,
    build_synthetic_ndr_event,
    default_sample_dataset_path,
    load_eval_dataset,
)
from evaluation.metrics import aggregate_metrics
from evaluation.report import write_evaluation_reports

FROZEN_EVAL_ANCHOR = datetime(2026, 12, 21, 10, 0, 0, tzinfo=IST)
DEFAULT_EVAL_DB_URL = "postgresql+psycopg://aryan@localhost:5432/dellivery_ndr_eval"


@dataclass(frozen=True)
class EvaluationRunResult:
    report: dict[str, Any]
    json_path: Path | None
    md_path: Path | None


def _get_git_revision(repo_root: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def _assert_isolated_database_url(db_url: str) -> None:
    """Prevent evaluation runs from ever writing to or truncating the pilot database."""
    parsed = make_url(db_url)
    db_name = (parsed.database or "").strip().lower()
    if db_name in {"dellivery_ndr", "postgres", ""}:
        raise ValueError(
            f"Refusing non-isolated database '{parsed.database}' for G1 evaluation. "
            "Use an isolated database such as 'dellivery_ndr_eval' or 'dellivery_ndr_test'."
        )


def _create_isolated_session_factory(eval_db_url: str):
    _assert_isolated_database_url(eval_db_url)
    engine = create_engine(eval_db_url, pool_pre_ping=True, future=True)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    return engine, factory


def _cleanup_eval_tables(engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE audit_logs, shipment_timeline, tms_operations, "
                "outreach_jobs, customer_opt_outs, polling_checkpoints, "
                "messages, conversations, ndr_events, shipments, brand_configs "
                "RESTART IDENTITY CASCADE"
            )
        )


def _build_eval_llm(
    provider_name: str, model_override: str | None
) -> tuple[LLMProvider, str]:
    if provider_name == "mock":
        return MockLLMProvider(), "deterministic-mock-v1"
    if provider_name == "gemini":
        settings = get_settings()
        api_key = settings.gemini_api_key or os.environ.get("GEMINI_API_KEY", "")
        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is required for '--provider gemini'. "
                "Refusing to silently fall back to mock results."
            )
        model = model_override or settings.gemini_model
        return GeminiLLMProvider(api_key=api_key, model=model), model
    if provider_name == "openai":
        settings = get_settings()
        api_key = settings.openai_api_key or os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is required for '--provider openai'. "
                "Refusing to silently fall back to mock results."
            )
        model = model_override or settings.openai_model
        return OpenAILLMProvider(
            api_key=api_key, model=model, base_url=settings.openai_base_url
        ), model
    raise ValueError(f"Unsupported provider: {provider_name}")


def run_evaluation(
    *,
    provider: str = "mock",
    dataset_path: Path | None = None,
    database_url: str | None = None,
    output_dir: Path | None = None,
    output_prefix: str | None = None,
    action_filter: str | None = None,
    conversation_id_filter: str | None = None,
    limit: int | None = None,
    simulate_deliveries: bool = False,
    gemini_model: str | None = None,
    db_session: Session | None = None,
    write_reports: bool = True,
) -> EvaluationRunResult:
    """Execute reproducible G1 replay across loaded records and generate safe reports."""
    repo_root = Path(__file__).resolve().parent.parent
    loaded: DatasetLoadResult = load_eval_dataset(
        dataset_path or default_sample_dataset_path(),
        expected_count=300,
        strict=False,
    )

    filtered: list[EvalConversationRecord] = list(loaded.records)
    if action_filter:
        filtered = [r for r in filtered if r.gold.action == action_filter]
    if conversation_id_filter:
        filtered = [r for r in filtered if r.conversation_id == conversation_id_filter]
    if limit is not None:
        filtered = filtered[:limit]

    clock = FrozenClock(FROZEN_EVAL_ANCHOR)
    llm_provider, model_name = _build_eval_llm(provider, gemini_model)
    eval_api_key = "eval-isolated-tms-key"

    synthetic_events = [
        build_synthetic_ndr_event(rec, idx, clock)
        for idx, rec in enumerate(filtered, start=1)
    ]

    mock_tms = MockTMSClient(
        events=synthetic_events,
        fault_config=MockFaultConfig(rate_limit_per_min=100000),
        clock=clock,
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=100000, sleep_fn=lambda _: None),
        clock=clock,
        sleep_fn=lambda _: None,
    )
    brand_svc = BrandConfigService()
    conv_svc = ConversationService(
        tms_service=tms_svc,
        llm_provider=llm_provider,
        clock=clock,
        brand_service=brand_svc,
    )

    own_engine = None
    if db_session is None:
        eval_db_url = database_url or os.environ.get("EVAL_DATABASE_URL") or DEFAULT_EVAL_DB_URL
        own_engine, factory = _create_isolated_session_factory(eval_db_url)
        session = factory()
        isolation_mode = f"isolated_postgres:{make_url(eval_db_url).database}"
    else:
        session = db_session
        isolation_mode = "isolated_test_session"

    record_results: list[RecordEvaluation] = []
    try:
        brand_svc.seed_pilot_brands(session)
        if synthetic_events:
            tms_svc.ingest_all_ndr_events(session, eval_api_key)

        for idx, rec in enumerate(filtered, start=1):
            # Re-anchor clock cleanly per conversation so date offsets stay deterministic
            rec_clock = FrozenClock(FROZEN_EVAL_ANCHOR)
            # Reset conversation service clock & mock_tms clock without altering shared DB
            conv_svc._clock = rec_clock
            mock_tms._clock = rec_clock
            tms_svc._clock = rec_clock
            synth_awb = f"DLVEVAL-{rec.conversation_id}"

            try:
                start_out = conv_svc.start_conversation(
                    session, synth_awb, eval_api_key, is_eval=True
                )
                conv_id = start_out.conversation_id

                if not rec.customer_turns:
                    # Exercise the deterministic one-reminder then ops-handover path cleanly
                    conv_svc.handle_no_response(
                        session, conv_id, actor=TimelineActor.WORKER
                    )
                    rec_clock.advance(minutes=20)
                    conv_svc.handle_no_response(
                        session, conv_id, actor=TimelineActor.WORKER
                    )
                else:
                    for turn_text in rec.customer_turns:
                        rec_clock.advance(seconds=30)
                        conv_svc.handle_customer_message(
                            session, conv_id, turn_text, eval_api_key
                        )

                # For opt_out records, verify post-opt-out outreach suppression explicitly
                opt_out_suppression_passed: bool | None = None
                conv_row = session.get(Conversation, conv_id)
                shipment_row = session.get(Shipment, conv_row.shipment_id) if conv_row else None
                if conv_row is None or shipment_row is None:
                    raise RuntimeError("Missing conversation or shipment row after replay")

                if rec.gold.action == "opt_out" and conv_row.state == ConversationState.OPTED_OUT:
                    follow_out = conv_svc.handle_customer_message(
                        session, conv_id, "Deliver tomorrow morning", eval_api_key
                    )
                    # Note: follow_out above logged no outbound message and did not invoke LLM
                    rem_out = conv_svc.handle_no_response(
                        session, conv_id, actor=TimelineActor.WORKER
                    )
                    opt_out_suppression_passed = (
                        follow_out.messages == [] and not rem_out.reminder_sent
                    )

                eval_row = evaluate_record_outcome(
                    db=session,
                    record=rec,
                    conv=conv_row,
                    shipment=shipment_row,
                    tms_client=mock_tms,
                    clock=FROZEN_EVAL_ANCHOR and rec_clock,
                    opt_out_suppression_passed=opt_out_suppression_passed,
                    simulate_deliveries=simulate_deliveries,
                    record_index=idx,
                )
                record_results.append(eval_row)
            except Exception as exc:
                session.rollback()
                record_results.append(
                    RecordEvaluation(
                        conversation_id=rec.conversation_id,
                        awb=synth_awb,
                        brand=rec.brand,
                        reason_code=rec.reason_code.value,
                        preferred_language=rec.language or "unspecified",
                        detected_language="unspecified",
                        gold_action=rec.gold.action,
                        predicted_action=UNCLASSIFIED_PREDICTION,
                        replay_failed=True,
                        failure_category="replay_exception",
                        failure_note=sanitize_exception_message(exc),
                    )
                )
    finally:
        if own_engine is not None:
            session.close()
            _cleanup_eval_tables(own_engine)
            own_engine.dispose()

    metrics = aggregate_metrics(
        records=record_results,
        total_loaded=loaded.total_lines,
        skipped=loaded.skipped,
        cost_alert_threshold_inr=get_settings().cost_alert_threshold_inr,
        provider=provider,
    )

    executed_at = datetime.now(IST)
    run_id = uuid.uuid4().hex[:8]
    if (
        provider == "mock"
        and action_filter is None
        and conversation_id_filter is None
        and limit is None
    ):
        deterministic_run_note = "full_300_deterministic_replay"
    else:
        deterministic_run_note = "filtered_or_live_run"

    report: dict[str, Any] = {
        "metadata": {
            "run_id": run_id,
            "executed_at": executed_at.isoformat(),
            "git_revision": _get_git_revision(repo_root),
            "provider": provider,
            "model": model_name,
            "clock_anchor": FROZEN_EVAL_ANCHOR.isoformat(),
            "dataset_path": str(loaded.path),
            "dataset_sha256": loaded.sha256,
            "isolation_mode": isolation_mode,
            "run_scope": deterministic_run_note,
            "filters": {
                "action": action_filter,
                "conversation_id": conversation_id_filter,
                "limit": limit,
            },
            "simulate_deliveries": simulate_deliveries,
        },
        **metrics.payload,
    }

    json_path: Path | None = None
    md_path: Path | None = None
    if write_reports:
        out_dir = output_dir or (repo_root / "evaluation" / "reports")
        prefix = output_prefix or (
            f"eval_{provider}_{executed_at.strftime('%Y%m%dT%H%M%S')}_{run_id}"
        )
        json_path, md_path = write_evaluation_reports(
            report_payload=report,
            output_dir=out_dir,
            file_prefix=prefix,
            raw_records=filtered,
        )

    return EvaluationRunResult(report=report, json_path=json_path, md_path=md_path)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run reproducible G1 evaluation on Dellivery NDR Rescue."
    )
    parser.add_argument(
        "--provider",
        choices=["mock", "gemini", "openai"],
        default="mock",
        help="LLM provider to evaluate (default: mock, offline and deterministic).",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=None,
        help="Path to labeled JSONL (default: delivery_pack_v1/sample_conversations.jsonl).",
    )
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help=f"Isolated PostgreSQL URL (default: EVAL_DATABASE_URL or {DEFAULT_EVAL_DB_URL}).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for JSON/Markdown reports (default: evaluation/reports).",
    )
    parser.add_argument(
        "--output-prefix",
        type=str,
        default=None,
        help="Explicit report filename prefix (never overwrites existing files).",
    )
    parser.add_argument("--action", type=str, default=None, help="Filter by gold.action.")
    parser.add_argument(
        "--conversation-id", type=str, default=None, help="Filter by conversation_id."
    )
    parser.add_argument("--limit", type=int, default=None, help="Max records to evaluate.")
    parser.add_argument(
        "--simulate-deliveries",
        action="store_true",
        help="Also compute synthetic simulated_delivery_outcomes (clearly labeled simulated).",
    )
    parser.add_argument(
        "--gemini-model",
        type=str,
        default=None,
        help="Override Gemini model name when --provider gemini.",
    )
    parser.add_argument(
        "--fail-on-safety",
        action="store_true",
        help="Exit non-zero if any safety violation is detected.",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    result = run_evaluation(
        provider=args.provider,
        dataset_path=args.dataset,
        database_url=args.database_url,
        output_dir=args.output_dir,
        output_prefix=args.output_prefix,
        action_filter=args.action,
        conversation_id_filter=args.conversation_id,
        limit=args.limit,
        simulate_deliveries=args.simulate_deliveries,
        gemini_model=args.gemini_model,
        write_reports=True,
    )
    cls = result.report["classification"]
    acct = result.report["accounting"]
    safety = result.report["safety"]
    print(
        f"G1 Eval complete | provider={args.provider} | "
        f"loaded={acct['total_loaded']} evaluated={acct['evaluated']} "
        f"skipped={acct['skipped']} failed={acct['replay_failed']} | "
        f"exact_acc={cls['exact_action_accuracy']} macro_f1={cls['macro_f1']} | "
        f"safety_violations={safety['total_violations']}"
    )
    if result.json_path and result.md_path:
        print(f"Reports: {result.json_path} | {result.md_path}")
    if args.fail_on_safety and safety["total_violations"] > 0:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
