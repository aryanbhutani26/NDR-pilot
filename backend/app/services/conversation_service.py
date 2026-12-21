import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.safety import (
    detect_pre_llm_safety,
    sanitize_outbound_reply,
    scrub_message_for_llm,
)
from app.agent.schemas import AgentTurnOutput, ReminderOutput
from app.agent.templates import render_message, render_opener
from app.agent.workflows import DeterministicPolicyEngine
from app.core.clock import Clock, SystemClock
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.pii import redact_text
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.mock_provider import MockLLMProvider
from app.integrations.tms.base import TMSError, TMSValidationError
from app.models.entities import (
    AuditLog,
    BrandConfig,
    Conversation,
    Message,
    NdrEvent,
    Shipment,
    ShipmentTimelineEvent,
)
from app.models.enums import (
    ConversationState,
    MessageSender,
    ShipmentStatus,
    TimelineActor,
)
from app.services.tms_service import ReliableTMSService

logger = get_logger(__name__)

_COST_PER_1K_INPUT_INR = Decimal("0.0150")
_COST_PER_1K_OUTPUT_INR = Decimal("0.0600")
_COST_PER_OUTBOUND_MSG_INR = Decimal("0.1500")

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_HINGLISH_RE = re.compile(
    r"\b(?:haan|nahi|kal|parso|bhai|bhaiya|bhej|karo|hai|sahi|chahiye|ghar|theek|galat|aaj)\b",
    re.I,
)


def _infer_lang_for_safety(text: str, fallback: str | None) -> str:
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if _HINGLISH_RE.search(text):
        return "hinglish"
    stripped = text.strip()
    if stripped.isascii() and len(stripped.split()) >= 2 and stripped.lower() != "stop":
        return "en"
    if fallback in {"en", "hi", "hinglish", "ta"}:
        return fallback
    return "en"


class ConversationService:
    """Orchestrates multilingual NDR conversations with deterministic state & TMS verification."""

    def __init__(
        self,
        tms_service: ReliableTMSService,
        llm_provider: LLMProvider,
        clock: Clock | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._tms = tms_service
        self._llm = llm_provider
        self._clock = clock or SystemClock()
        self._settings = settings or get_settings()
        self._policy = DeterministicPolicyEngine()

    def _cost_source_label(self) -> str:
        return "mock" if isinstance(self._llm, MockLLMProvider) else "gemini"

    def _compute_llm_cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        llm_cost = (Decimal(input_tokens) / Decimal(1000)) * _COST_PER_1K_INPUT_INR + (
            Decimal(output_tokens) / Decimal(1000)
        ) * _COST_PER_1K_OUTPUT_INR
        return llm_cost.quantize(Decimal("0.0001"))

    def _compute_msg_cost(self, messages_sent: int) -> Decimal:
        return (Decimal(messages_sent) * _COST_PER_OUTBOUND_MSG_INR).quantize(Decimal("0.0001"))

    def _default_language(self, shipment: Shipment, brand_cfg: BrandConfig | None) -> str:
        if shipment.preferred_language in {"en", "hi", "hinglish", "ta"}:
            return shipment.preferred_language
        if brand_cfg and brand_cfg.supported_languages:
            first = brand_cfg.supported_languages[0]
            if first in {"en", "hi", "hinglish", "ta"}:
                return first
        return "en"

    def start_conversation(
        self,
        db: Session,
        awb: str,
        api_key: str,
        is_eval: bool = False,
        language_override: str | None = None,
    ) -> AgentTurnOutput:
        shipment = db.scalar(select(Shipment).where(Shipment.awb == awb))
        if shipment is None:
            remote = self._tms.get_shipment_from_tms(api_key, awb)
            raise ValueError(
                f"Shipment {remote.awb} exists in TMS but NDR event has not been ingested yet"
            )

        if shipment.opted_out:
            raise ValueError(f"Cannot start outreach for opted-out shipment {awb}")

        ndr_event = db.scalar(
            select(NdrEvent)
            .where(NdrEvent.shipment_id == shipment.id)
            .order_by(NdrEvent.attempted_at.desc())
        )
        if ndr_event is None:
            raise ValueError(f"No NDR event found for shipment {awb}")

        brand_cfg = db.scalar(select(BrandConfig).where(BrandConfig.name == shipment.brand))
        lang = (
            language_override
            if language_override in {"en", "hi", "hinglish", "ta"}
            else self._default_language(shipment, brand_cfg)
        )

        now = self._clock.now()
        if ndr_event.first_contacted_at is None:
            ndr_event.first_contacted_at = now
            sla_deadline = ndr_event.attempted_at + timedelta(
                minutes=self._settings.sla_contact_minutes
            )
            ndr_event.sla_breached = now > sla_deadline

        conv = Conversation(
            shipment_id=shipment.id,
            ndr_event_id=ndr_event.id,
            awb=shipment.awb,
            state=ConversationState.CONTACTED,
            detected_language=lang,
            collected_entities={},
            is_eval=is_eval,
            last_outbound_at=now,
            cost_inr=self._compute_msg_cost(1),
            cost_source=self._cost_source_label(),
        )
        db.add(conv)
        db.flush()

        opener = render_opener(
            language=lang,
            reason_code=ndr_event.reason_code.value,
            brand=shipment.brand,
            awb=shipment.awb,
            cod_amount=shipment.cod_amount,
        )
        opener = sanitize_outbound_reply(opener, opener)
        db.add(
            Message(
                conversation_id=conv.id,
                sender=MessageSender.AGENT,
                content=opener,
                language=lang,
                redacted_summary=f"Outbound NDR opener ({ndr_event.reason_code.value})",
            )
        )
        if shipment.current_status == ShipmentStatus.NDR_OPEN:
            shipment.current_status = ShipmentStatus.CONTACTED

        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type="OUTBOUND_SENT",
                actor=TimelineActor.AGENT,
                summary=f"Initial outreach sent in {lang} (SLA breached: {ndr_event.sla_breached})",
                metadata_json={"language": lang, "sla_breached": ndr_event.sla_breached},
            )
        )
        db.commit()

        return AgentTurnOutput(
            conversation_id=conv.id,
            awb=conv.awb,
            state=conv.state,
            language=lang,
            messages=[opener],
            cost_inr=conv.cost_inr,
        )

    def handle_customer_message(
        self,
        db: Session,
        conversation_id: uuid.UUID,
        text: str,
        api_key: str,
    ) -> AgentTurnOutput:
        conv = db.scalar(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
        if conv is None:
            raise ValueError(f"Conversation {conversation_id} not found")

        shipment = db.get(Shipment, conv.shipment_id)
        ndr_event = db.get(NdrEvent, conv.ndr_event_id)
        assert shipment is not None and ndr_event is not None

        now = self._clock.now()
        lang_hint = _infer_lang_for_safety(text, conv.detected_language)
        conv.last_customer_message_at = now

        # Persist inbound customer message immediately and commit before any slow LLM I/O
        db.add(
            Message(
                conversation_id=conv.id,
                sender=MessageSender.CUSTOMER,
                content=text,
                language=lang_hint,
                redacted_summary=redact_text(
                    text, (shipment.customer_name, shipment.customer_phone)
                ),
            )
        )
        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type="CUSTOMER_REPLIED",
                actor=TimelineActor.CUSTOMER,
                summary=f"Customer message received in {lang_hint}",
                metadata_json={"language": lang_hint},
            )
        )

        # Suppress automation if human took over or conversation is in terminal suppressed states
        if conv.human_takeover or conv.state in {
            ConversationState.HUMAN_REVIEW,
            ConversationState.OPTED_OUT,
            ConversationState.CLOSED,
        }:
            db.commit()
            return AgentTurnOutput(
                conversation_id=conv.id,
                awb=conv.awb,
                state=conv.state,
                language=conv.detected_language or lang_hint,
                messages=[],
                human_takeover=conv.human_takeover,
                opted_out=shipment.opted_out,
                cost_inr=conv.cost_inr,
            )

        # 1. Pre-LLM deterministic safety gate (STOP, abuse, financial promises, off-topic)
        safety = detect_pre_llm_safety(text)
        if safety.trigger == "opt_out":
            return self._handle_opt_out(db, conv, shipment, ndr_event, lang_hint, api_key)

        if safety.trigger == "abuse":
            conv.state = ConversationState.CLOSED
            conv.detected_language = lang_hint
            conv.resolved_at = now
            reply = render_message(lang_hint, "close_politely", awb=shipment.awb)
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang_hint,
                timeline_type="CLOSED_ABUSE",
                timeline_summary="Closed politely after abusive message; no TMS write-back",
            )

        if safety.trigger == "no_promise":
            conv.detected_language = lang_hint
            reply = render_message(lang_hint, "no_promise", awb=shipment.awb)
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang_hint,
                timeline_type="SAFETY_NO_PROMISE",
                timeline_summary="Declined discount/refund request per brand policy",
            )

        if safety.trigger == "off_topic":
            conv.detected_language = lang_hint
            reply = render_message(
                lang_hint, "redirect", brand=shipment.brand, awb=shipment.awb
            )
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang_hint,
                timeline_type="OFF_TOPIC_REDIRECT",
                timeline_summary="Redirected off-topic query back to delivery",
            )

        # Snapshot fields and release lock while calling external LLM provider
        current_state = conv.state
        detected_lang = conv.detected_language
        active_intent = conv.active_intent
        entities = dict(conv.collected_entities)
        reason_code = ndr_event.reason_code
        brand = shipment.brand
        awb = shipment.awb
        cod_amount = shipment.cod_amount
        scrubbed = scrub_message_for_llm(
            text,
            stored_customer_name=shipment.customer_name,
            stored_customer_phone=shipment.customer_phone,
            stored_address_line1=shipment.address_line1,
            allow_new_address=(
                reason_code.value == "ADDRESS_ISSUE" or active_intent == "address_update"
            ),
        )
        db.commit()

        # 2. LLM structured extraction outside DB row lock
        extracted = self._llm.extract_turn(
            sanitized_message=scrubbed,
            reason_code=reason_code.value,
            current_state=current_state.value,
            preferred_language=detected_lang,
        )

        # 3. Re-acquire lock on Conversation and verify no concurrent takeover/opt-out occurred
        conv = db.scalar(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
        assert conv is not None
        shipment = db.get(Shipment, conv.shipment_id)
        ndr_event = db.get(NdrEvent, conv.ndr_event_id)
        assert shipment is not None and ndr_event is not None

        if conv.human_takeover or shipment.opted_out or conv.state in {
            ConversationState.HUMAN_REVIEW,
            ConversationState.OPTED_OUT,
            ConversationState.CLOSED,
        }:
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=shipment.id,
                    awb=shipment.awb,
                    conversation_id=conv.id,
                    event_type="AUTOMATION_SUPPRESSED_TAKEOVER",
                    actor=TimelineActor.SYSTEM,
                    summary="Automated reply suppressed due to concurrent takeover or opt-out",
                )
            )
            db.commit()
            return AgentTurnOutput(
                conversation_id=conv.id,
                awb=conv.awb,
                state=conv.state,
                language=conv.detected_language or lang_hint,
                messages=[],
                human_takeover=conv.human_takeover,
                opted_out=shipment.opted_out,
                cost_inr=conv.cost_inr,
            )

        conv.detected_language = extracted.language
        conv.llm_input_tokens += extracted.usage.input_tokens
        conv.llm_output_tokens += extracted.usage.output_tokens
        conv.cost_inr += self._compute_llm_cost(
            extracted.usage.input_tokens, extracted.usage.output_tokens
        )
        conv.cost_source = self._cost_source_label()

        # 4. Deterministic policy & workflow engine
        decision = self._policy.decide(
            current_state=conv.state,
            reason_code=reason_code,
            extracted=extracted,
            entities=entities,
            brand=brand,
            awb=awb,
            cod_amount=cod_amount,
            clock=self._clock,
            check_pincode_fn=lambda pin: self._tms.check_pincode(api_key, pin),
        )

        conv.active_intent = decision.active_intent
        conv.collected_entities = decision.collected_entities
        for ev_type, ev_summary in decision.timeline_events:
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=shipment.id,
                    awb=shipment.awb,
                    conversation_id=conv.id,
                    event_type=ev_type,
                    actor=TimelineActor.AGENT,
                    summary=ev_summary,
                )
            )

        # 5. Execute deterministically & verify before confirming
        if decision.execute_action and decision.pending_action:
            conv.state = ConversationState.EXECUTING
            db.flush()
            return self._execute_verified_action(
                db=db,
                conv=conv,
                shipment=shipment,
                ndr_event=ndr_event,
                action=decision.pending_action,
                lang=decision.language,
                api_key=api_key,
            )

        conv.state = decision.next_state
        if conv.state == ConversationState.HUMAN_REVIEW:
            conv.human_takeover = True
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=shipment.id,
                    awb=shipment.awb,
                    conversation_id=conv.id,
                    event_type="HUMAN_ESCALATED",
                    actor=TimelineActor.AGENT,
                    summary=f"Escalated to operations ({decision.escalate_reason})",
                )
            )

        reply = render_message(decision.language, decision.reply_key, **decision.reply_params)
        reply = sanitize_outbound_reply(reply, reply)
        conv.last_outbound_at = self._clock.now()
        conv.cost_inr += self._compute_msg_cost(1)
        db.add(
            Message(
                conversation_id=conv.id,
                sender=MessageSender.AGENT,
                content=reply,
                language=decision.language,
                redacted_summary=f"Agent reply ({decision.reply_key})",
            )
        )
        db.commit()

        return AgentTurnOutput(
            conversation_id=conv.id,
            awb=conv.awb,
            state=conv.state,
            language=decision.language,
            messages=[reply],
            human_takeover=conv.human_takeover,
            opted_out=shipment.opted_out,
            cost_inr=conv.cost_inr,
        )

    def _handle_opt_out(
        self,
        db: Session,
        conv: Conversation,
        shipment: Shipment,
        ndr_event: NdrEvent,
        lang: str,
        api_key: str,
    ) -> AgentTurnOutput:
        idem_key = f"OPT_OUT:{shipment.awb}:{ndr_event.ndr_id}"
        try:
            op_res = self._tms.opt_out(
                db=db,
                api_key=api_key,
                awb=shipment.awb,
                idempotency_key=idem_key,
                conversation_id=conv.id,
            )
        except TMSError as exc:
            logger.error("Opt-out TMS failure for %s: %s", shipment.awb, type(exc).__name__)
            conv.state = ConversationState.ACTION_FAILED
            db.commit()
            raise

        op_ref = op_res.result.operation_ref if op_res.result else None
        conv.detected_language = lang
        conv.active_intent = "opt_out"
        if not op_res.verified:
            conv.state = ConversationState.HUMAN_REVIEW
            reply = render_message(lang, "action_ambiguous", awb=shipment.awb)
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang,
                timeline_type="OPT_OUT_AMBIGUOUS",
                timeline_summary="Opt-out pending TMS verification",
                operation_ref=op_ref,
            )

        conv.state = ConversationState.OPTED_OUT
        conv.resolved_at = self._clock.now()
        db.add(
            AuditLog(
                actor_type="customer",
                actor_id=shipment.awb,
                action="OPT_OUT_RECORDED",
                resource_type="shipment",
                resource_id=shipment.awb,
                details={"ndr_id": ndr_event.ndr_id, "verified": True, "operation_ref": op_ref},
            )
        )
        reply = render_message(lang, "opt_out")
        return self._finalize_reply(
            db=db,
            conv=conv,
            shipment=shipment,
            reply=reply,
            lang=lang,
            timeline_type="OPT_OUT_PROCESSED",
            timeline_summary="Customer opted out via STOP; future outreach suppressed",
            action_executed="opt_out",
            tms_verified=True,
            operation_ref=op_ref,
        )

    def _execute_verified_action(
        self,
        db: Session,
        conv: Conversation,
        shipment: Shipment,
        ndr_event: NdrEvent,
        action: str,
        lang: str,
        api_key: str,
    ) -> AgentTurnOutput:
        entities = conv.collected_entities
        try:
            if action == "reattempt":
                sched_date = date.fromisoformat(str(entities["scheduled_date"]))
                slot = str(entities["slot"])
                op_res = self._tms.schedule_reattempt(
                    db=db,
                    api_key=api_key,
                    awb=shipment.awb,
                    scheduled_date=sched_date,
                    slot=slot,
                    idempotency_key=f"SCHEDULE_REATTEMPT:{shipment.awb}:{ndr_event.ndr_id}",
                    conversation_id=conv.id,
                )
                op_ref = op_res.result.operation_ref if op_res.result else "PENDING"
                reply_params = {
                    "brand": shipment.brand,
                    "awb": shipment.awb,
                    "date": sched_date.strftime("%a %d %b %Y"),
                    "slot": slot,
                    "op_ref": op_ref,
                }
            elif action == "address_update":
                op_res = self._tms.update_address(
                    db=db,
                    api_key=api_key,
                    awb=shipment.awb,
                    line1=str(entities["line1"]),
                    landmark=str(entities["landmark"]),
                    pincode=str(entities["pincode"]),
                    idempotency_key=f"UPDATE_ADDRESS:{shipment.awb}:{conv.id}",
                    conversation_id=conv.id,
                )
                op_ref = op_res.result.operation_ref if op_res.result else "PENDING"
                reply_params = {
                    "awb": shipment.awb,
                    "pincode": str(entities["pincode"]),
                    "op_ref": op_ref,
                }
            elif action == "prepaid":
                op_res = self._tms.create_payment_link(
                    db=db,
                    api_key=api_key,
                    awb=shipment.awb,
                    amount_inr=shipment.cod_amount,
                    idempotency_key=f"CREATE_PAYMENT_LINK:{shipment.awb}:{ndr_event.ndr_id}",
                    conversation_id=conv.id,
                )
                op_ref = op_res.result.operation_ref if op_res.result else "PENDING"
                reply_params = {
                    "awb": shipment.awb,
                    "payment_link": (
                        op_res.result.payment_link_url
                        if op_res.result and op_res.result.payment_link_url
                        else shipment.payment_link_url or ""
                    ),
                    "op_ref": op_ref,
                }
            elif action == "rto":
                op_res = self._tms.mark_rto(
                    db=db,
                    api_key=api_key,
                    awb=shipment.awb,
                    reason=str(entities.get("rto_reason", "CUSTOMER_REFUSED")),
                    idempotency_key=f"MARK_RTO:{shipment.awb}:{ndr_event.ndr_id}",
                    conversation_id=conv.id,
                )
                op_ref = op_res.result.operation_ref if op_res.result else "PENDING"
                reply_params = {
                    "brand": shipment.brand,
                    "awb": shipment.awb,
                    "op_ref": op_ref,
                }
            else:
                raise ValueError(f"Unsupported pending action: {action}")
        except TMSValidationError as exc:
            logger.warning("Validation blocked action %s on %s: %s", action, shipment.awb, exc)
            conv.state = ConversationState.ACTION_FAILED
            reply = render_message(lang, "escalate_ops", brand=shipment.brand, awb=shipment.awb)
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang,
                timeline_type="ACTION_VALIDATION_FAILED",
                timeline_summary=f"Action {action} rejected by TMS validation",
            )
        except TMSError as exc:
            logger.error("TMS execution error on %s: %s", shipment.awb, type(exc).__name__)
            conv.state = ConversationState.ACTION_FAILED
            reply = render_message(lang, "escalate_ops", brand=shipment.brand, awb=shipment.awb)
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang,
                timeline_type="ACTION_EXECUTION_FAILED",
                timeline_summary=f"Action {action} failed after retries",
            )

        if not op_res.verified:
            conv.state = ConversationState.HUMAN_REVIEW
            conv.human_takeover = True
            reply = render_message(lang, "action_ambiguous", awb=shipment.awb)
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang,
                timeline_type="HUMAN_ESCALATED",
                timeline_summary=f"Escalated {action} for ambiguous write verification",
                action_executed=action,
                tms_verified=False,
                operation_ref=op_res.operation.tms_operation_ref,
            )

        conv.state = ConversationState.RESOLVED
        conv.resolved_at = self._clock.now()
        resolved_key = "resolved_address" if action == "address_update" else f"resolved_{action}"
        reply = render_message(lang, resolved_key, **reply_params)
        return self._finalize_reply(
            db=db,
            conv=conv,
            shipment=shipment,
            reply=reply,
            lang=lang,
            timeline_type="CONVERSATION_RESOLVED",
            timeline_summary=f"Conversation resolved via verified {action}",
            action_executed=action,
            tms_verified=True,
            operation_ref=op_ref,
        )

    def _finalize_reply(
        self,
        db: Session,
        conv: Conversation,
        shipment: Shipment,
        reply: str,
        lang: str,
        timeline_type: str,
        timeline_summary: str,
        action_executed: str | None = None,
        tms_verified: bool = False,
        operation_ref: str | None = None,
    ) -> AgentTurnOutput:
        safe_reply = sanitize_outbound_reply(reply, reply)
        conv.last_outbound_at = self._clock.now()
        conv.cost_inr += self._compute_msg_cost(1)
        db.add(
            Message(
                conversation_id=conv.id,
                sender=MessageSender.AGENT,
                content=safe_reply,
                language=lang,
                redacted_summary=timeline_summary,
            )
        )
        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type=timeline_type,
                actor=TimelineActor.AGENT,
                operation_ref=operation_ref,
                summary=timeline_summary,
            )
        )
        db.commit()
        return AgentTurnOutput(
            conversation_id=conv.id,
            awb=conv.awb,
            state=conv.state,
            language=lang,
            messages=[safe_reply],
            action_executed=action_executed,
            tms_verified=tms_verified,
            human_takeover=conv.human_takeover,
            opted_out=shipment.opted_out,
            cost_inr=conv.cost_inr,
        )

    def handle_no_response(
        self,
        db: Session,
        conversation_id: uuid.UUID,
        actor: TimelineActor = TimelineActor.AGENT,
    ) -> ReminderOutput:
        """Enforce the strict one-reminder policy followed by ops handover."""
        conv = db.scalar(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
        if conv is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        shipment = db.get(Shipment, conv.shipment_id)
        assert shipment is not None

        if conv.human_takeover or shipment.opted_out or conv.state in {
            ConversationState.RESOLVED,
            ConversationState.CLOSED,
            ConversationState.OPTED_OUT,
            ConversationState.HUMAN_REVIEW,
        }:
            return ReminderOutput(
                conversation_id=conv.id,
                state=conv.state,
                reminder_sent=False,
                handed_to_ops=False,
            )

        now = self._clock.now()
        lang = conv.detected_language or "en"
        if conv.reminder_count == 0:
            conv.reminder_count = 1
            conv.reminder_sent_at = now
            conv.last_outbound_at = now
            conv.cost_inr += self._compute_msg_cost(1)
            msg = render_message(lang, "reminder", brand=shipment.brand, awb=shipment.awb)
            db.add(
                Message(
                    conversation_id=conv.id,
                    sender=MessageSender.AGENT,
                    content=msg,
                    language=lang,
                    redacted_summary="One-time non-response reminder",
                )
            )
            db.add(
                ShipmentTimelineEvent(
                    shipment_id=shipment.id,
                    awb=shipment.awb,
                    conversation_id=conv.id,
                    event_type="REMINDER_SENT",
                    actor=actor,
                    summary="Sent single non-response reminder (1/1)",
                )
            )
            db.commit()
            return ReminderOutput(
                conversation_id=conv.id,
                state=conv.state,
                reminder_sent=True,
                handed_to_ops=False,
                messages=[msg],
            )

        conv.state = ConversationState.HUMAN_REVIEW
        conv.human_takeover = True
        shipment.current_status = ShipmentStatus.HUMAN_REVIEW
        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type="OPS_HANDOVER_NO_REPLY",
                actor=(
                    TimelineActor.WORKER if actor == TimelineActor.WORKER else TimelineActor.SYSTEM
                ),
                summary=(
                    "Customer did not reply after 1 reminder; handed over to operations"
                ),
            )
        )
        db.commit()
        return ReminderOutput(
            conversation_id=conv.id,
            state=conv.state,
            reminder_sent=False,
            handed_to_ops=True,
        )

    def takeover_conversation(
        self, db: Session, conversation_id: uuid.UUID, operator_id: str
    ) -> Conversation:
        conv = db.scalar(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
        if conv is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        shipment = db.get(Shipment, conv.shipment_id)
        assert shipment is not None

        conv.human_takeover = True
        conv.assigned_operator = operator_id
        conv.state = ConversationState.HUMAN_REVIEW
        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type="HUMAN_TAKEOVER",
                actor=TimelineActor.OPERATOR,
                summary=f"Conversation taken over by operator {operator_id}",
            )
        )
        db.add(
            AuditLog(
                actor_type="operator",
                actor_id=operator_id,
                action="HUMAN_TAKEOVER",
                resource_type="conversation",
                resource_id=str(conv.id),
                details={"awb": shipment.awb},
            )
        )
        db.commit()
        return conv

    def release_conversation(
        self, db: Session, conversation_id: uuid.UUID, operator_id: str
    ) -> Conversation:
        conv = db.scalar(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
        if conv is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        shipment = db.get(Shipment, conv.shipment_id)
        assert shipment is not None

        conv.human_takeover = False
        conv.assigned_operator = None
        if conv.state == ConversationState.HUMAN_REVIEW:
            conv.state = ConversationState.CONTACTED
        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type="HUMAN_RELEASED",
                actor=TimelineActor.OPERATOR,
                summary=f"Conversation released back to automation by {operator_id}",
            )
        )
        db.add(
            AuditLog(
                actor_type="operator",
                actor_id=operator_id,
                action="HUMAN_RELEASE",
                resource_type="conversation",
                resource_id=str(conv.id),
                details={"awb": shipment.awb},
            )
        )
        db.commit()
        return conv

    def add_operator_message(
        self, db: Session, conversation_id: uuid.UUID, operator_id: str, text: str
    ) -> Message:
        conv = db.scalar(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
        if conv is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        shipment = db.get(Shipment, conv.shipment_id)
        assert shipment is not None

        conv.human_takeover = True
        conv.assigned_operator = operator_id
        conv.last_outbound_at = self._clock.now()
        msg = Message(
            conversation_id=conv.id,
            sender=MessageSender.OPERATOR,
            content=text,
            language=conv.detected_language,
            redacted_summary=f"Operator message by {operator_id}",
        )
        db.add(msg)
        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type="OPERATOR_MESSAGE_SENT",
                actor=TimelineActor.OPERATOR,
                summary=f"Operator {operator_id} sent manual message",
            )
        )
        db.add(
            AuditLog(
                actor_type="operator",
                actor_id=operator_id,
                action="OPERATOR_REPLY",
                resource_type="conversation",
                resource_id=str(conv.id),
                details={"awb": shipment.awb},
            )
        )
        db.commit()
        db.refresh(msg)
        return msg
