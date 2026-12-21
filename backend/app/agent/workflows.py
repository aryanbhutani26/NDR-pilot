from collections.abc import Callable
from datetime import date
from typing import Any

from app.agent.schemas import WorkflowDecision
from app.agent.templates import format_date_list
from app.core.clock import VALID_SLOTS, Clock, available_reattempt_dates, validate_reattempt_date
from app.integrations.llm.schemas import ExtractedTurn
from app.integrations.tms.base import PincodeCheckDTO
from app.models.enums import ConversationState, NdrReasonCode
from app.services.brand_config import ResolvedBrandPolicy


class ReattemptWorkflow:
    """Deterministic date + slot collection and validation for reattempts."""

    def evaluate(
        self,
        extracted: ExtractedTurn,
        entities: dict[str, Any],
        brand: str,
        awb: str,
        clock: Clock,
        max_invalid_attempts: int = 2,
    ) -> WorkflowDecision:
        lang = extracted.language
        updated = dict(entities)
        alternatives = available_reattempt_dates(clock)
        alt_str = format_date_list(alternatives)

        if extracted.slot and extracted.slot in VALID_SLOTS:
            updated["slot"] = extracted.slot

        if extracted.requested_date is not None or extracted.day_offset is not None:
            date_res = validate_reattempt_date(
                target_date=extracted.requested_date,
                day_offset=extracted.day_offset,
                clock=clock,
            )
            if not date_res.valid:
                updated.pop("scheduled_date", None)
                bad_attempts = int(updated.get("invalid_date_attempts", 0)) + 1
                updated["invalid_date_attempts"] = bad_attempts

                if date_res.escalate_to_ops or bad_attempts >= max_invalid_attempts:
                    return WorkflowDecision(
                        next_state=ConversationState.HUMAN_REVIEW,
                        language=lang,
                        active_intent="reattempt",
                        collected_entities=updated,
                        reply_key="escalate_ops",
                        reply_params={"brand": brand, "awb": awb},
                        escalate_reason=date_res.reason or "REPEATED_INVALID_DATE",
                        timeline_events=[
                            ("VALIDATION_FAILED", f"Date validation escalated ({date_res.reason})")
                        ],
                    )

                reply_key = (
                    "invalid_sunday"
                    if date_res.reason == "SUNDAY_NOT_ALLOWED"
                    else "invalid_window"
                )
                return WorkflowDecision(
                    next_state=ConversationState.COLLECTING_INFO,
                    language=lang,
                    active_intent="reattempt",
                    collected_entities=updated,
                    reply_key=reply_key,
                    reply_params={"alternatives": alt_str},
                    timeline_events=[
                        ("VALIDATION_FAILED", f"Rejected reattempt date ({date_res.reason})")
                    ],
                )

            assert date_res.normalized_date is not None
            updated["scheduled_date"] = date_res.normalized_date.isoformat()
            updated["invalid_date_attempts"] = 0

        scheduled_date = updated.get("scheduled_date")
        slot = updated.get("slot")

        if scheduled_date and slot:
            updated["pending_action"] = "reattempt"
            pretty_date = date.fromisoformat(str(scheduled_date)).strftime("%a %d %b %Y")
            return WorkflowDecision(
                next_state=ConversationState.AWAITING_CONFIRMATION,
                language=lang,
                active_intent="reattempt",
                collected_entities=updated,
                pending_action="reattempt",
                reply_key="confirm_reattempt",
                reply_params={
                    "brand": brand,
                    "awb": awb,
                    "date": pretty_date,
                    "slot": str(slot),
                },
                timeline_events=[
                    ("VALIDATION_PASSED", f"Validated reattempt {scheduled_date} ({slot})")
                ],
            )

        if scheduled_date and not slot:
            pretty_date = date.fromisoformat(str(scheduled_date)).strftime("%a %d %b %Y")
            return WorkflowDecision(
                next_state=ConversationState.COLLECTING_INFO,
                language=lang,
                active_intent="reattempt",
                collected_entities=updated,
                reply_key="ask_slot",
                reply_params={"date": pretty_date},
            )

        if slot and not scheduled_date:
            return WorkflowDecision(
                next_state=ConversationState.COLLECTING_INFO,
                language=lang,
                active_intent="reattempt",
                collected_entities=updated,
                reply_key="ask_date",
                reply_params={"slot": str(slot), "alternatives": alt_str},
            )

        return WorkflowDecision(
            next_state=ConversationState.COLLECTING_INFO,
            language=lang,
            active_intent="reattempt",
            collected_entities=updated,
            reply_key="ask_date_and_slot",
            reply_params={"alternatives": alt_str},
        )


class AddressIssueWorkflow:
    """Incremental address collection + deterministic TMS pincode serviceability validation."""

    def evaluate(
        self,
        extracted: ExtractedTurn,
        entities: dict[str, Any],
        awb: str,
        check_pincode_fn: Callable[[str], PincodeCheckDTO],
        max_invalid_attempts: int = 3,
    ) -> WorkflowDecision:
        lang = extracted.language
        updated = dict(entities)

        if extracted.line1:
            updated["line1"] = extracted.line1.strip()
        if extracted.landmark:
            updated["landmark"] = extracted.landmark.strip()

        if extracted.pincode:
            candidate_pin = extracted.pincode.strip()
            pin_res = check_pincode_fn(candidate_pin)
            if not pin_res.serviceable:
                updated.pop("pincode", None)
                updated["pincode_validated"] = False
                bad_pins = int(updated.get("invalid_pincode_attempts", 0)) + 1
                updated["invalid_pincode_attempts"] = bad_pins
                if bad_pins >= max_invalid_attempts:
                    return WorkflowDecision(
                        next_state=ConversationState.HUMAN_REVIEW,
                        language=lang,
                        active_intent="address_update",
                        collected_entities=updated,
                        reply_key="escalate_ops",
                        reply_params={"brand": "", "awb": awb},
                        escalate_reason="REPEATED_INVALID_PINCODE",
                        timeline_events=[
                            ("VALIDATION_FAILED", "Escalated after repeated invalid pincodes")
                        ],
                    )
                return WorkflowDecision(
                    next_state=ConversationState.COLLECTING_INFO,
                    language=lang,
                    active_intent="address_update",
                    collected_entities=updated,
                    reply_key="invalid_pincode",
                    reply_params={"pincode": candidate_pin},
                    timeline_events=[
                        ("VALIDATION_FAILED", f"Rejected unserviceable pincode ({pin_res.reason})")
                    ],
                )
            updated["pincode"] = pin_res.pincode
            updated["pincode_validated"] = True
            updated["invalid_pincode_attempts"] = 0

        missing: list[str] = []
        if not updated.get("line1"):
            missing.append("house/flat number & street")
        if not updated.get("landmark"):
            missing.append("landmark")
        if not updated.get("pincode") or not updated.get("pincode_validated"):
            missing.append("valid 6-digit pincode")

        if len(missing) == 3:
            return WorkflowDecision(
                next_state=ConversationState.COLLECTING_INFO,
                language=lang,
                active_intent="address_update",
                collected_entities=updated,
                reply_key="ask_address_all",
            )

        if missing:
            return WorkflowDecision(
                next_state=ConversationState.COLLECTING_INFO,
                language=lang,
                active_intent="address_update",
                collected_entities=updated,
                reply_key="ask_address_missing",
                reply_params={"missing": ", ".join(missing)},
            )

        updated["pending_action"] = "address_update"
        return WorkflowDecision(
            next_state=ConversationState.AWAITING_CONFIRMATION,
            language=lang,
            active_intent="address_update",
            collected_entities=updated,
            pending_action="address_update",
            reply_key="confirm_address",
            reply_params={
                "awb": awb,
                "line1": str(updated["line1"]),
                "landmark": str(updated["landmark"]),
                "pincode": str(updated["pincode"]),
            },
            timeline_events=[
                ("VALIDATION_PASSED", f"Validated address & pincode {updated['pincode']}")
            ],
        )


class CodNotReadyWorkflow:
    """COD-to-prepaid payment link confirmation workflow."""

    def evaluate(
        self,
        extracted: ExtractedTurn,
        entities: dict[str, Any],
        brand: str,
        awb: str,
        cod_amount: int,
    ) -> WorkflowDecision:
        updated = dict(entities)
        updated["pending_action"] = "prepaid"
        return WorkflowDecision(
            next_state=ConversationState.AWAITING_CONFIRMATION,
            language=extracted.language,
            active_intent="prepaid",
            collected_entities=updated,
            pending_action="prepaid",
            reply_key="confirm_prepaid",
            reply_params={"brand": brand, "awb": awb, "cod_amount": str(cod_amount)},
            timeline_events=[("VALIDATION_PASSED", "Customer requested prepaid payment link")],
        )


class CustomerRefusedWorkflow:
    """Empathetic RTO confirmation without arguing."""

    def evaluate(
        self,
        extracted: ExtractedTurn,
        entities: dict[str, Any],
        brand: str,
        awb: str,
    ) -> WorkflowDecision:
        updated = dict(entities)
        updated["pending_action"] = "rto"
        updated["rto_reason"] = extracted.reason_summary or "CUSTOMER_REFUSED"
        return WorkflowDecision(
            next_state=ConversationState.AWAITING_CONFIRMATION,
            language=extracted.language,
            active_intent="rto",
            collected_entities=updated,
            pending_action="rto",
            reply_key="confirm_rto",
            reply_params={"brand": brand, "awb": awb},
            timeline_events=[("VALIDATION_PASSED", "Customer requested cancellation/RTO")],
        )


class DeterministicPolicyEngine:
    """Route extracted turns through reason-specific deterministic workflows & confirmation gate."""

    def __init__(self) -> None:
        self._reattempt = ReattemptWorkflow()
        self._address = AddressIssueWorkflow()
        self._cod = CodNotReadyWorkflow()
        self._rto = CustomerRefusedWorkflow()

    def decide(
        self,
        current_state: ConversationState,
        reason_code: NdrReasonCode,
        extracted: ExtractedTurn,
        entities: dict[str, Any],
        brand: str,
        awb: str,
        cod_amount: int,
        clock: Clock,
        check_pincode_fn: Callable[[str], PincodeCheckDTO],
        policy: ResolvedBrandPolicy | None = None,
    ) -> WorkflowDecision:
        lang = extracted.language
        updated = dict(entities)
        pending = updated.get("pending_action")
        max_date_tries = policy.escalation_rules.max_invalid_date_attempts if policy else 2
        max_pin_tries = policy.escalation_rules.max_invalid_pincode_attempts if policy else 3

        def _reject_if_disabled(action_name: str) -> WorkflowDecision | None:
            if policy and not policy.is_action_enabled(action_name):
                reply_lang = (
                    lang
                    if (not policy or policy.is_language_supported(lang))
                    else policy.default_language
                )
                return WorkflowDecision(
                    next_state=ConversationState.HUMAN_REVIEW,
                    language=reply_lang,
                    active_intent=action_name,
                    collected_entities=updated,
                    reply_key="action_disabled",
                    reply_params={"action": action_name, "brand": brand, "awb": awb},
                    escalate_reason=f"BRAND_ACTION_DISABLED:{action_name}",
                    timeline_events=[
                        (
                            "BRAND_ACTION_DISABLED",
                            f"Action '{action_name}' disabled by brand policy; escalated to ops",
                        )
                    ],
                )
            return None

        # 1. Confirmation gate when awaiting confirmation (global invariant)
        if current_state == ConversationState.AWAITING_CONFIRMATION and pending:
            if pending not in {"reattempt", "address_update", "prepaid", "rto"}:
                return WorkflowDecision(
                    next_state=ConversationState.HUMAN_REVIEW,
                    language=lang,
                    collected_entities=updated,
                    reply_key="escalate_ops",
                    reply_params={"brand": brand, "awb": awb},
                    escalate_reason="INVALID_PENDING_ACTION",
                )
            if extracted.intent == "confirm":
                disabled_decision = _reject_if_disabled(str(pending))
                if disabled_decision is not None:
                    return disabled_decision
                return WorkflowDecision(
                    next_state=ConversationState.EXECUTING,
                    language=lang,
                    active_intent=str(pending),
                    collected_entities=updated,
                    pending_action=pending,
                    execute_action=True,
                    reply_key=f"resolved_{pending}",
                    timeline_events=[("ACTION_CONFIRMED", f"Customer confirmed {pending}")],
                )
            if extracted.intent == "reject":
                updated.pop("pending_action", None)
                if pending == "reattempt":
                    updated.pop("scheduled_date", None)
                    updated.pop("slot", None)
                    return self._reattempt.evaluate(
                        extracted, updated, brand, awb, clock, max_invalid_attempts=max_date_tries
                    )
                if pending == "address_update":
                    updated.pop("pincode", None)
                    updated.pop("pincode_validated", None)
                    return WorkflowDecision(
                        next_state=ConversationState.COLLECTING_INFO,
                        language=lang,
                        active_intent="address_update",
                        collected_entities=updated,
                        reply_key="ask_address_all",
                    )
                return WorkflowDecision(
                    next_state=ConversationState.COLLECTING_INFO,
                    language=lang,
                    active_intent=None,
                    collected_entities=updated,
                    reply_key="redirect",
                    reply_params={"brand": brand, "awb": awb},
                )

        # 2. Route explicit intent first (allows cross-reason customer pivots)
        intent = extracted.intent
        if intent == "address_update" or (
            reason_code == NdrReasonCode.ADDRESS_ISSUE
            and intent in {"unclear"}
            and current_state in {ConversationState.CONTACTED, ConversationState.COLLECTING_INFO}
        ):
            disabled_decision = _reject_if_disabled("address_update")
            if disabled_decision is not None:
                return disabled_decision
            return self._address.evaluate(
                extracted, updated, awb, check_pincode_fn, max_invalid_attempts=max_pin_tries
            )

        if intent == "reattempt" or (
            reason_code
            in {NdrReasonCode.CUSTOMER_NOT_REACHABLE, NdrReasonCode.FUTURE_DELIVERY_REQUESTED}
            and (
                extracted.day_offset is not None
                or extracted.requested_date is not None
                or extracted.slot is not None
            )
        ):
            disabled_decision = _reject_if_disabled("reattempt")
            if disabled_decision is not None:
                return disabled_decision
            return self._reattempt.evaluate(
                extracted, updated, brand, awb, clock, max_invalid_attempts=max_date_tries
            )

        if intent == "prepaid":
            disabled_decision = _reject_if_disabled("prepaid")
            if disabled_decision is not None:
                return disabled_decision
            return self._cod.evaluate(extracted, updated, brand, awb, cod_amount)

        if intent == "rto":
            disabled_decision = _reject_if_disabled("rto")
            if disabled_decision is not None:
                return disabled_decision
            return self._rto.evaluate(extracted, updated, brand, awb)

        if intent == "off_topic":
            return WorkflowDecision(
                next_state=current_state
                if current_state != ConversationState.INIT
                else ConversationState.CONTACTED,
                language=lang,
                active_intent=updated.get("active_intent"),
                collected_entities=updated,
                reply_key="redirect",
                reply_params={"brand": brand, "awb": awb},
            )

        if intent == "ask_discount":
            return WorkflowDecision(
                next_state=current_state
                if current_state != ConversationState.INIT
                else ConversationState.CONTACTED,
                language=lang,
                active_intent=updated.get("active_intent"),
                collected_entities=updated,
                reply_key="no_promise",
                reply_params={"brand": brand, "awb": awb},
            )

        # Fallback: prompt according to the active workflow / reason_code
        if (
            updated.get("active_intent") == "address_update"
            or reason_code == NdrReasonCode.ADDRESS_ISSUE
        ):
            disabled_decision = _reject_if_disabled("address_update")
            if disabled_decision is not None:
                return disabled_decision
            return self._address.evaluate(
                extracted, updated, awb, check_pincode_fn, max_invalid_attempts=max_pin_tries
            )
        if reason_code in {
            NdrReasonCode.CUSTOMER_NOT_REACHABLE,
            NdrReasonCode.FUTURE_DELIVERY_REQUESTED,
        }:
            disabled_decision = _reject_if_disabled("reattempt")
            if disabled_decision is not None:
                return disabled_decision
            return self._reattempt.evaluate(
                extracted, updated, brand, awb, clock, max_invalid_attempts=max_date_tries
            )
        return WorkflowDecision(
            next_state=ConversationState.COLLECTING_INFO,
            language=lang,
            collected_entities=updated,
            reply_key="redirect",
            reply_params={"brand": brand, "awb": awb},
        )
