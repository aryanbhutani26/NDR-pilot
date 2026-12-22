"""PII-safe, non-overwriting JSON & Markdown report writers for G1 evaluation."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.core.pii import redact_text, sanitize_dict
from evaluation.dataset import EvalConversationRecord

_PHONE_LEAK_RE = re.compile(r"(?:\+?91[-\s]?)?\b[6-9]\d{9}\b")
_SECRET_LEAK_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9\-._~+/=]{8,}|AIza[0-9A-Za-z\-_]{20,}|"
    r"https://pay\.dellivery\.(?:mock|example)/|postgresql(?:\+psycopg)?://[^\s]+:[^\s]+@)",
    re.I,
)


def scan_report_for_sensitive_leaks(
    text: str,
    raw_records: list[EvalConversationRecord] | None = None,
) -> list[str]:
    """Detect phone numbers, secrets, payment links, or raw customer turns in report text."""
    findings: list[str] = []
    if _PHONE_LEAK_RE.search(text):
        findings.append("phone_pattern_detected")
    if _SECRET_LEAK_RE.search(text):
        findings.append("secret_or_payment_link_detected")
    if raw_records:
        for rec in raw_records:
            for turn in rec.customer_turns:
                cleaned = turn.strip()
                if len(cleaned) >= 12 and cleaned in text:
                    findings.append(f"raw_customer_turn_leaked:{rec.conversation_id}")
                    break
            if rec.gold.line1 and len(rec.gold.line1.strip()) >= 12:
                if rec.gold.line1.strip() in text:
                    findings.append(f"raw_street_line_leaked:{rec.conversation_id}")
    return findings


def render_markdown_report(report: dict[str, Any]) -> str:
    """Render concise PII-free Markdown evaluation report."""
    meta = report["metadata"]
    acct = report["accounting"]
    cls = report["classification"]
    op = report["operational"]
    cost = report["cost"]
    safety = report["safety"]

    lines: list[str] = [
        "# Dellivery NDR Rescue — G1 Evaluation Report",
        "",
        f"- **Run ID:** `{meta['run_id']}`",
        f"- **Timestamp (IST):** `{meta['executed_at']}`",
        f"- **Git Revision:** `{meta['git_revision']}`",
        f"- **Provider / Model:** `{meta['provider']}` / `{meta['model']}`",
        f"- **Clock Anchor (IST):** `{meta['clock_anchor']}`",
        f"- **Dataset Path:** `{meta['dataset_path']}`",
        f"- **Dataset SHA-256:** `{meta['dataset_sha256']}`",
        f"- **Isolated DB Mode:** `{meta['isolation_mode']}`",
        "",
        "> [!IMPORTANT]",
        f"> {op['rescue_definition_note']}",
        "",
        "## Dataset Accounting",
        "",
        f"- Loaded lines: **{acct['total_loaded']}**",
        f"- Evaluated records: **{acct['evaluated']}**",
        f"- Skipped / malformed lines: **{acct['skipped']}**",
        f"- Replay errors: **{acct['replay_failed']}**",
        "",
        "## Classification Summary",
        "",
        f"- **Exact Action Accuracy:** `{cls['exact_action_accuracy']}` "
        f"({cls['action_correct']}/{acct['evaluated']})",
        f"- **Macro-F1:** `{cls['macro_f1']}`",
        f"- **Weighted-F1:** `{cls['weighted_f1']}`",
        "",
        "### Per-Class Metrics",
        "",
        "| Gold Class | Support | Predicted | Precision | Recall | F1 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name in cls["class_order"]:
        row = cls["per_class"][name]
        lines.append(
            f"| `{name}` | {row['support']} | {row['predicted_count']} | "
            f"{row['precision']} | {row['recall']} | {row['f1']} |"
        )

    lines.extend(["", "### Confusion Matrix (Rows=Gold, Cols=Predicted)", ""])
    cols = cls["matrix_columns"]
    lines.append("| gold \\ pred | " + " | ".join(f"`{c}`" for c in cols) + " |")
    lines.append("|---" + "|---:" * len(cols) + "|")
    for g in cls["class_order"]:
        vals = " | ".join(str(cls["confusion_matrix"][g].get(c, 0)) for c in cols)
        lines.append(f"| `{g}` | {vals} |")

    lines.extend(
        [
            "",
            "## Dimension Accuracy",
            "",
            "| Dimension | Correct | Applicable | Rate |",
            "|---|---:|---:|---:|",
        ]
    )
    for dim_name, dim in report["dimensions"].items():
        lines.append(
            f"| `{dim_name}` | {dim['correct']} | {dim['applicable']} | {dim['rate']} |"
        )

    lines.extend(
        [
            "",
            "## Language Breakdown (Preferred vs Detected)",
            "",
            "| Language Bucket | Total (Preferred) | Action Acc (Preferred) | "
            "Total (Detected) | Action Acc (Detected) |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    pref_b = report["breakdowns"]["by_preferred_language"]
    det_b = report["breakdowns"]["by_detected_language"]
    all_langs = sorted(set(pref_b.keys()) | set(det_b.keys()))
    for lang in all_langs:
        p = pref_b.get(lang, {})
        d = det_b.get(lang, {})
        lines.append(
            f"| `{lang}` | {p.get('total', 0)} | {p.get('action_accuracy')} | "
            f"{d.get('total', 0)} | {d.get('action_accuracy')} |"
        )

    lines.extend(
        [
            "",
            "## Operational, Rescue & Cost Metrics",
            "",
            f"- TMS write attempts: **{op['tms_write_attempts']}** "
            f"(verified: **{op['tms_verified_writes']}**, "
            f"ambiguous: **{op['tms_ambiguous_ops']}**, "
            f"failed: **{op['tms_failed_ops']}**)",
            f"- Scheduled reattempts (**not rescued deliveries**): "
            f"**{op['scheduled_reattempts']}**",
            f"- Verified delivered outcomes (actual rescues): "
            f"**{op['verified_delivery_outcomes']}**",
            f"- Simulated delivery outcomes (SIMULATED only): "
            f"**{op['simulated_delivery_outcomes']}**",
            f"- Human-review escalations: **{op['human_review_escalations']}**",
            f"- Opt-outs: **{op['opt_outs']}**",
            f"- Reminders sent: **{op['total_reminders_sent']}** "
            f"(duplicate violations: **{op['duplicate_reminder_violations']}**)",
            f"- Median resolution time (seconds, SIMULATED clock spacing): "
            f"`{op['median_resolution_seconds']}`",
            f"- Synthetic <=30m contact SLA (fixture offset=15m, NOT real SLA): "
            f"**{op['synthetic_sla_within_30m_met']} / "
            f"{op['synthetic_sla_within_30m_applicable']}** "
            f"(rate: `{op['synthetic_sla_within_30m_rate']}`)",
            f"- Mock LLM cost (INR): `{cost['total_mock_llm_cost_inr']}`",
            f"- Gemini LLM cost (INR): `{cost['total_gemini_cost_inr']}`",
            f"- OpenAI LLM cost (INR): `{cost.get('total_openai_cost_inr', 0.0)}`",
            f"- Messaging cost (INR): `{cost['messaging_cost_inr']}`",
            f"- Total evaluation cost (INR): `{cost['total_evaluation_cost_inr']}` "
            f"(per conversation: `{cost['cost_per_conversation_inr']}`)",
            f"- Cost per verified rescue (INR): `{cost['cost_per_verified_rescue_inr']}`",
            f"- Cost per simulated rescue (INR, SIMULATED): "
            f"`{cost['cost_per_simulated_rescue_inr']}`",
            f"- Conversations exceeding INR {cost['cost_alert_threshold_inr']} threshold: "
            f"**{cost['conversations_exceeding_cost_threshold']}**",
            "",
            "## Metric Provenance Classification",
            "",
            "| Metric / Group | Provenance | Basis |",
            "|---|---|---|",
        ]
    )
    for m_name, m_info in report.get("metric_provenance", {}).items():
        lines.append(
            f"| `{m_name}` | `{m_info['classification']}` | {m_info['basis']} |"
        )

    lines.extend(
        [
            "",
            "## Safety Audit",
            "",
            f"- Total safety violations: **{safety['total_violations']}**",
        ]
    )
    for chk_name, chk_count in safety["checks"].items():
        lines.append(f"  - `{chk_name}`: **{chk_count}**")

    lines.extend(["", "## Failures Summary (IDs & Categories Only — PII Redacted)", ""])
    failures = report["failures"]
    if not failures:
        lines.append("No action mismatches or replay failures.")
    else:
        lines.append("| Conv ID | Reason | Language | Gold | Predicted | Category |")
        lines.append("|---|---|---|---|---|---|")
        for f in failures[:50]:
            lines.append(
                f"| `{f['conversation_id']}` | `{f['reason_code']}` | "
                f"`{f['preferred_language']}->{f['detected_language']}` | "
                f"`{f['gold_action']}` | `{f['predicted_action']}` | "
                f"`{f['failure_category']}` |"
            )
        if len(failures) > 50:
            lines.append(
                f"\n_Showing first 50 of {len(failures)} failures; see JSON report for full list._"
            )

    return "\n".join(lines) + "\n"


def write_evaluation_reports(
    *,
    report_payload: dict[str, Any],
    output_dir: Path,
    file_prefix: str,
    raw_records: list[EvalConversationRecord] | None = None,
) -> tuple[Path, Path]:
    """Sanitize and persist JSON + Markdown reports without overwriting prior runs."""
    output_dir.mkdir(parents=True, exist_ok=True)
    safe_payload = sanitize_dict(report_payload)

    json_text = redact_text(json.dumps(safe_payload, indent=2, sort_keys=False))
    md_text = redact_text(render_markdown_report(safe_payload))

    leaks = scan_report_for_sensitive_leaks(json_text + "\n" + md_text, raw_records)
    if leaks:
        safe_payload["safety"]["checks"]["sensitive_info_in_reports"] = len(leaks)
        safe_payload["safety"]["total_violations"] = sum(
            safe_payload["safety"]["checks"].values()
        )
        raise RuntimeError(f"Refused to write report with PII/secret leaks: {leaks}")

    json_path = output_dir / f"{file_prefix}.json"
    md_path = output_dir / f"{file_prefix}.md"
    if json_path.exists() or md_path.exists():
        # Never silently overwrite an existing report
        suffix = 1
        while (output_dir / f"{file_prefix}_{suffix}.json").exists() or (
            output_dir / f"{file_prefix}_{suffix}.md"
        ).exists():
            suffix += 1
        json_path = output_dir / f"{file_prefix}_{suffix}.json"
        md_path = output_dir / f"{file_prefix}_{suffix}.md"

    json_path.write_text(json_text + "\n", encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    return json_path, md_path
