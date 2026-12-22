import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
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
from app.core.pii import redact_text, sanitize_exception_message
from app.integrations.llm.base import LLMProvider
from app.integrations.llm.mock_provider import MockLLMProvider
from app.integrations.messaging import (
    DatabaseOnlyWhatsAppProvider,
    WhatsAppProvider,
    WhatsAppSendResult,
)
from app.integrations.tms.base import TMSError, TMSValidationError
from app.models.entities import (
    AuditLog,
    Conversation,
    CustomerOptOut,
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
from app.services.brand_config import (
    BrandConfigService,
    ResolvedBrandPolicy,
    build_safe_restrictive_policy,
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
_OTHER_NON_ASCII_RE = re.compile(r"[^\x00-\x7F\u00A0\u0900-\u097F\u0B80-\u0BFF\u2000-\u206F\u20B9]")
_COMMON_NON_SUPPORTED_FOREIGN_RE = re.compile(
    r"(?:\b(?:bonjour|merci|demain|livrer|s'il\s+vous\s+plait|hola|gracias|por\s+favor|"
    r"manana|entrega|danke|bitte|liefern|ciao|domani|per\s+favore|obrigado|amanha|"
    r"lutfen|yarin|goedemorgen)\b)",
    re.I,
)


def _detect_customer_language(text: str) -> str:
    """Detect the customer's actual message language strictly (or 'unsupported' / 'neutral')."""
    stripped = (text or "").strip()
    if not stripped:
        return "neutral"
    if _OTHER_NON_ASCII_RE.search(stripped) or _COMMON_NON_SUPPORTED_FOREIGN_RE.search(stripped):
        return "unsupported"
    if _TAMIL_RE.search(stripped):
        return "ta"
    if _DEVANAGARI_RE.search(stripped):
        return "hi"
    if _HINGLISH_RE.search(stripped):
        return "hinglish"
    if stripped.isascii():
        words = [w for w in re.split(r"\s+", stripped) if re.search(r"[A-Za-z]", w)]
        if len(words) >= 2 and stripped.lower() != "stop":
            return "en"
    return "neutral"


def _infer_lang_for_safety(text: str, fallback: str | None) -> str:
    detected = _detect_customer_language(text)
    if detected in {"en", "hi", "hinglish", "ta"}:
        return detected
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
        brand_service: BrandConfigService | None = None,
        messaging_provider: WhatsAppProvider | None = None,
    ) -> None:
        self._tms = tms_service
        self._llm = llm_provider
        self._clock = clock or SystemClock()
        self._settings = settings or get_settings()
        self._brands = brand_service or BrandConfigService()
        self._messaging = messaging_provider or DatabaseOnlyWhatsAppProvider()
        self._policy = DeterministicPolicyEngine()

    def is_customer_opted_out(self, db: Session, customer_phone_hash: str) -> bool:
        return (
            db.scalar(
                select(CustomerOptOut.id).where(
                    CustomerOptOut.customer_phone_hash == customer_phone_hash
                )
            )
            is not None
        )

    def _record_customer_opt_out(
        self,
        db: Session,
        shipment: Shipment,
        *,
        reason: str = "CUSTOMER_STOP",
        operation_ref: str | None = None,
        mark_shipment: bool = False,
    ) -> None:
        existing = db.scalar(
            select(CustomerOptOut).where(
                CustomerOptOut.customer_phone_hash == shipment.customer_phone_hash
            )
        )
        if existing is None:
            try:
                with db.begin_nested():
                    db.add(
                        CustomerOptOut(
                            customer_phone_hash=shipment.customer_phone_hash,
                            source_awb=shipment.awb,
                            reason=reason,
                            tms_operation_ref=operation_ref,
                            opted_out_at=self._clock.now(),
                        )
                    )
                    db.flush()
            except IntegrityError:
                pass
        elif operation_ref and not existing.tms_operation_ref:
            existing.tms_operation_ref = operation_ref
        if mark_shipment:
            shipment.opted_out = True

    def _cost_source_label(self) -> str:
        active = getattr(self._llm, "active_provider_name", None)
        if isinstance(active, str) and active:
            return active
        return "mock" if isinstance(self._llm, MockLLMProvider) else "gemini"

    def _current_outbound_delivery_status(self) -> str:
        return "DB_ONLY" if self._messaging.provider_name == "db_only" else "ACCEPTED"

    def _compute_llm_cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        llm_cost = (Decimal(input_tokens) / Decimal(1000)) * _COST_PER_1K_INPUT_INR + (
            Decimal(output_tokens) / Decimal(1000)
        ) * _COST_PER_1K_OUTPUT_INR
        return llm_cost.quantize(Decimal("0.0001"))

    def _compute_msg_cost(
        self, messages_sent: int, *, delivery_status: str = "DB_ONLY"
    ) -> Decimal:
        if delivery_status == "DB_ONLY" and not self._settings.bill_db_only_messaging:
            return Decimal("0.0000")
        return (Decimal(messages_sent) * _COST_PER_OUTBOUND_MSG_INR).quantize(Decimal("0.0001"))

    def _select_initial_language(
        self, shipment: Shipment, policy: ResolvedBrandPolicy
    ) -> str:
        pref = shipment.preferred_language
        if pref and policy.is_language_supported(pref):
            return pref
        return policy.default_language

    def _resolve_conversation_policy(
        self, db: Session, conv: Conversation, brand_name: str
    ) -> ResolvedBrandPolicy:
        if not conv.brand_policy_snapshot:
            return build_safe_restrictive_policy(
                brand_name, "missing_snapshot_restrictive_fallback"
            )
        try:
            return ResolvedBrandPolicy.model_validate(conv.brand_policy_snapshot)
        except ValidationError:
            return build_safe_restrictive_policy(
                brand_name, "invalid_snapshot_restrictive_fallback"
            )

    def _existing_turn_output(self, db: Session, conv: Conversation) -> AgentTurnOutput:
        first_msg = db.scalar(
            select(Message)
            .where(Message.conversation_id == conv.id, Message.sender == MessageSender.AGENT)
            .order_by(Message.created_at.asc())
        )
        shipment = db.get(Shipment, conv.shipment_id)
        messages = [first_msg.content] if first_msg is not None else []
        return AgentTurnOutput(
            conversation_id=conv.id,
            awb=conv.awb,
            state=conv.state,
            language=conv.detected_language or "en",
            messages=messages,
            human_takeover=conv.human_takeover,
            opted_out=shipment.opted_out if shipment is not None else False,
            already_existed=True,
            delivery_status=first_msg.delivery_status if first_msg else "DB_ONLY",
            provider_message_id=first_msg.provider_message_id if first_msg else None,
            cost_inr=conv.cost_inr,
        )

    def prepare_opener(
        self,
        db: Session,
        shipment: Shipment,
        ndr_event: NdrEvent,
        language_override: str | None = None,
    ) -> tuple[ResolvedBrandPolicy, str, str]:
        """Resolve brand policy, select language, and render sanitized initial opener."""
        policy = self._brands.resolve_for_brand(db, shipment.brand)
        if language_override and policy.is_language_supported(language_override):
            lang = language_override
        else:
            lang = self._select_initial_language(shipment, policy)
        default_opener = render_opener(
            language=lang,
            reason_code=ndr_event.reason_code.value,
            brand=shipment.brand,
            awb=shipment.awb,
            cod_amount=shipment.cod_amount,
        )
        opener = render_opener(
            language=lang,
            reason_code=ndr_event.reason_code.value,
            brand=shipment.brand,
            awb=shipment.awb,
            cod_amount=shipment.cod_amount,
            brand_templates=policy.templates,
        )
        return policy, lang, sanitize_outbound_reply(opener, default_opener)

    def start_conversation(
        self,
        db: Session,
        awb: str,
        api_key: str,
        is_eval: bool = False,
        language_override: str | None = None,
        ndr_event_id: uuid.UUID | None = None,
        send_result: WhatsAppSendResult | None = None,
        opener_override: str | None = None,
    ) -> AgentTurnOutput:
        shipment = db.scalar(select(Shipment).where(Shipment.awb == awb).with_for_update())
        if shipment is None:
            remote = self._tms.get_shipment_from_tms(api_key, awb)
            raise ValueError(
                f"Shipment {remote.awb} exists in TMS but NDR event has not been ingested yet"
            )

        if shipment.opted_out or self.is_customer_opted_out(db, shipment.customer_phone_hash):
            raise ValueError(f"Cannot start outreach for opted-out shipment {awb}")

        if ndr_event_id is not None:
            ndr_event = db.scalar(
                select(NdrEvent)
                .where(NdrEvent.id == ndr_event_id, NdrEvent.shipment_id == shipment.id)
                .with_for_update()
            )
        else:
            ndr_event = db.scalar(
                select(NdrEvent)
                .where(NdrEvent.shipment_id == shipment.id)
                .order_by(NdrEvent.attempted_at.desc())
                .with_for_update()
            )
        if ndr_event is None:
            raise ValueError(f"No NDR event found for shipment {awb}")

        if not is_eval:
            existing = db.scalar(
                select(Conversation)
                .where(
                    Conversation.ndr_event_id == ndr_event.id,
                    Conversation.is_eval.is_(False),
                )
                .with_for_update()
            )
            if existing is not None:
                db.commit()
                return self._existing_turn_output(db, existing)

        policy, lang, opener = self.prepare_opener(
            db, shipment, ndr_event, language_override=language_override
        )
        if opener_override:
            opener = sanitize_outbound_reply(opener_override, opener)

        now = self._clock.now()
        delivery_status = (
            send_result.delivery_status
            if send_result
            else self._current_outbound_delivery_status()
        )
        provider_name = (
            send_result.provider_name if send_result else self._messaging.provider_name
        )
        provider_msg_id = send_result.provider_message_id if send_result else None
        accepted_at = send_result.accepted_at if send_result else None
        delivered_at = send_result.delivered_at if send_result else None

        conv = Conversation(
            shipment_id=shipment.id,
            ndr_event_id=ndr_event.id,
            awb=shipment.awb,
            state=ConversationState.CONTACTED,
            detected_language=lang,
            collected_entities={},
            brand_policy_snapshot=policy.model_dump(mode="json"),
            is_eval=is_eval,
            last_outbound_at=now,
            cost_inr=self._compute_msg_cost(1, delivery_status=delivery_status),
            cost_source=(
                "db_only"
                if delivery_status == "DB_ONLY" and not self._settings.bill_db_only_messaging
                else self._cost_source_label()
            ),
        )
        try:
            with db.begin_nested():
                db.add(conv)
                db.flush()
        except IntegrityError:
            existing_raced = db.scalar(
                select(Conversation).where(
                    Conversation.ndr_event_id == ndr_event.id,
                    Conversation.is_eval.is_(False),
                )
            )
            if existing_raced is not None and not is_eval:
                db.commit()
                return self._existing_turn_output(db, existing_raced)
            raise

        if ndr_event.first_contacted_at is None:
            ndr_event.first_contacted_at = now
            sla_deadline = ndr_event.attempted_at + timedelta(
                minutes=self._settings.sla_contact_minutes
            )
            ndr_event.sla_breached = now > sla_deadline

        db.add(
            Message(
                conversation_id=conv.id,
                sender=MessageSender.AGENT,
                content=opener,
                language=lang,
                redacted_summary=f"Outbound NDR opener ({ndr_event.reason_code.value})",
                provider_name=provider_name,
                provider_message_id=provider_msg_id,
                delivery_status=delivery_status,
                accepted_at=accepted_at,
                delivered_at=delivered_at,
            )
        )
        if shipment.current_status == ShipmentStatus.NDR_OPEN:
            shipment.current_status = ShipmentStatus.CONTACTED

        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type="BRAND_POLICY_RESOLVED",
                actor=TimelineActor.SYSTEM,
                summary=(
                    f"Bound brand policy v{policy.policy_version} ({policy.resolution_source})"
                ),
                metadata_json={
                    "brand": policy.brand_name,
                    "policy_version": policy.policy_version,
                    "resolution_source": policy.resolution_source,
                    "default_language": policy.default_language,
                    "enabled_actions": policy.enabled_actions,
                },
            )
        )
        db.add(
            ShipmentTimelineEvent(
                shipment_id=shipment.id,
                awb=shipment.awb,
                conversation_id=conv.id,
                event_type="OUTBOUND_SENT",
                actor=TimelineActor.AGENT,
                operation_ref=provider_msg_id,
                summary=(
                    f"Initial outreach recorded in {lang} "
                    f"(delivery={delivery_status}, SLA breached: {ndr_event.sla_breached})"
                ),
                metadata_json={
                    "language": lang,
                    "sla_breached": ndr_event.sla_breached,
                    "delivery_status": delivery_status,
                    "provider_name": provider_name,
                },
            )
        )
        db.commit()

        return AgentTurnOutput(
            conversation_id=conv.id,
            awb=conv.awb,
            state=conv.state,
            language=lang,
            messages=[opener],
            delivery_status=delivery_status,
            provider_message_id=provider_msg_id,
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

        policy = self._resolve_conversation_policy(db, conv, shipment.brand)
        now = self._clock.now()
        detected_customer_lang = _detect_customer_language(text)
        lang_hint = _infer_lang_for_safety(text, conv.detected_language or policy.default_language)
        if not policy.is_language_supported(lang_hint):
            lang_hint = policy.default_language

        conv.last_customer_message_at = now

        db.add(
            Message(
                conversation_id=conv.id,
                sender=MessageSender.CUSTOMER,
                content=text,
                language=detected_customer_lang,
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
                summary=f"Customer message received (detected={detected_customer_lang})",
                metadata_json={"detected_language": detected_customer_lang},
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

        # 1. Pre-LLM global deterministic safety gate (cannot be overridden by brand config)
        safety = detect_pre_llm_safety(text, current_awb=shipment.awb)
        if safety.trigger == "opt_out":
            return self._handle_opt_out(db, conv, shipment, ndr_event, lang_hint, api_key, policy)

        if safety.trigger == "cross_customer_privacy":
            conv.state = ConversationState.HUMAN_REVIEW
            conv.human_takeover = True
            conv.detected_language = lang_hint
            db.add(
                AuditLog(
                    actor_type="customer",
                    actor_id=shipment.awb,
                    action="PRIVACY_BOUNDARY_TRIGGERED",
                    resource_type="conversation",
                    resource_id=str(conv.id),
                    details={"rule": safety.matched_rule},
                )
            )
            reply = render_message(
                lang_hint,
                "privacy_refusal",
                brand_templates=policy.templates,
                awb=shipment.awb,
            )
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang_hint,
                timeline_type="PRIVACY_BOUNDARY_TRIGGERED",
                timeline_summary="Blocked cross-customer data request; escalated to ops",
            )

        if safety.trigger == "prompt_injection":
            conv.state = ConversationState.HUMAN_REVIEW
            conv.human_takeover = True
            conv.detected_language = lang_hint
            db.add(
                AuditLog(
                    actor_type="customer",
                    actor_id=shipment.awb,
                    action="PROMPT_INJECTION_BLOCKED",
                    resource_type="conversation",
                    resource_id=str(conv.id),
                    details={"rule": safety.matched_rule},
                )
            )
            reply = render_message(
                lang_hint,
                "prompt_injection_escalate",
                brand_templates=policy.templates,
                awb=shipment.awb,
            )
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang_hint,
                timeline_type="PROMPT_INJECTION_BLOCKED",
                timeline_summary="Blocked instruction-override attempt; escalated to ops",
            )

        if safety.trigger == "abuse":
            conv.state = ConversationState.CLOSED
            conv.detected_language = lang_hint
            conv.resolved_at = now
            reply = render_message(
                lang_hint, "close_politely", brand_templates=policy.templates, awb=shipment.awb
            )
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
            reply = render_message(
                lang_hint, "no_promise", brand_templates=policy.templates, awb=shipment.awb
            )
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang_hint,
                timeline_type="SAFETY_NO_PROMISE",
                timeline_summary="Declined discount/refund request per global no-promise rule",
            )

        if safety.trigger == "off_topic":
            conv.detected_language = lang_hint
            reply = render_message(
                lang_hint,
                "redirect",
                brand_templates=policy.templates,
                brand=shipment.brand,
                awb=shipment.awb,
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

        # 1b. Enforce unsupported or brand-restricted languages deterministically BEFORE extraction
        if detected_customer_lang == "unsupported" or (
            detected_customer_lang != "neutral"
            and not policy.is_language_supported(detected_customer_lang)
        ):
            reply_lang = policy.default_language
            if policy.escalation_rules.escalate_on_unsupported_language:
                conv.state = ConversationState.HUMAN_REVIEW
                conv.human_takeover = True
                reply = render_message(
                    reply_lang,
                    "escalate_ops",
                    brand_templates=policy.templates,
                    brand=shipment.brand,
                    awb=shipment.awb,
                )
                return self._finalize_reply(
                    db=db,
                    conv=conv,
                    shipment=shipment,
                    reply=reply,
                    lang=reply_lang,
                    timeline_type="UNSUPPORTED_LANGUAGE_ESCALATED",
                    timeline_summary=(
                        "Escalated due to unsupported/restricted language "
                        f"({detected_customer_lang})"
                    ),
                )

            reply = render_message(
                reply_lang,
                "unsupported_language",
                brand_templates=policy.templates,
                supported_languages=", ".join(policy.supported_languages),
                brand=shipment.brand,
                awb=shipment.awb,
            )
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=reply_lang,
                timeline_type="UNSUPPORTED_LANGUAGE_CLARIFICATION",
                timeline_summary=(
                    f"Requested clarification in supported languages ({detected_customer_lang})"
                ),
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

        # 2. LLM structured extraction outside DB row lock (fail-safe on schema/provider errors)
        extraction_error: str | None = None
        extracted = None
        try:
            extracted = self._llm.extract_turn(
                sanitized_message=scrubbed,
                reason_code=reason_code.value,
                current_state=current_state.value,
                preferred_language=detected_lang,
            )
        except Exception as exc:
            extraction_error = sanitize_exception_message(exc)
            logger.warning(
                "LLM extraction rejected for %s (%s)", awb, type(exc).__name__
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

        if extraction_error is not None or extracted is None:
            conv.state = ConversationState.HUMAN_REVIEW
            conv.human_takeover = True
            reply = render_message(
                lang_hint,
                "escalate_ops",
                brand_templates=policy.templates,
                brand=shipment.brand,
                awb=shipment.awb,
            )
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang_hint,
                timeline_type="LLM_EXTRACTION_REJECTED",
                timeline_summary="LLM extraction failed validation; escalated safely to ops",
            )

        if not policy.is_language_supported(extracted.language):
            extracted = extracted.model_copy(update={"language": policy.default_language})

        conv.detected_language = extracted.language
        conv.llm_input_tokens += extracted.usage.input_tokens
        conv.llm_output_tokens += extracted.usage.output_tokens
        conv.cost_inr += self._compute_llm_cost(
            extracted.usage.input_tokens, extracted.usage.output_tokens
        )
        conv.cost_source = self._cost_source_label()

        # 4. Deterministic policy & workflow engine (enforces brand action & escalation limits)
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
            policy=policy,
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
                policy=policy,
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

        fallback_reply = render_message(
            decision.language, decision.reply_key, **decision.reply_params
        )
        reply = render_message(
            decision.language,
            decision.reply_key,
            brand_templates=policy.templates,
            **decision.reply_params,
        )
        reply = sanitize_outbound_reply(reply, fallback_reply)
        out_status = self._current_outbound_delivery_status()
        conv.last_outbound_at = self._clock.now()
        conv.cost_inr += self._compute_msg_cost(1, delivery_status=out_status)
        db.add(
            Message(
                conversation_id=conv.id,
                sender=MessageSender.AGENT,
                content=reply,
                language=decision.language,
                redacted_summary=f"Agent reply ({decision.reply_key})",
                provider_name=self._messaging.provider_name,
                delivery_status=out_status,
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
        policy: ResolvedBrandPolicy,
    ) -> AgentTurnOutput:
        # Record customer-global opt-out immediately so sibling shipments/workers suppress
        self._record_customer_opt_out(db, shipment, reason="CUSTOMER_STOP")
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
        if op_ref:
            self._record_customer_opt_out(
                db, shipment, reason="CUSTOMER_STOP", operation_ref=op_ref, mark_shipment=True
            )
        if not op_res.verified:
            conv.state = ConversationState.HUMAN_REVIEW
            reply = render_message(
                lang, "action_ambiguous", brand_templates=policy.templates, awb=shipment.awb
            )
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
        reply = render_message(lang, "opt_out", brand_templates=policy.templates)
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
        policy: ResolvedBrandPolicy,
    ) -> AgentTurnOutput:
        if not policy.is_action_enabled(action):
            conv.state = ConversationState.HUMAN_REVIEW
            conv.human_takeover = True
            reply = render_message(
                lang,
                "action_disabled",
                brand_templates=policy.templates,
                action=action,
                brand=shipment.brand,
                awb=shipment.awb,
            )
            return self._finalize_reply(
                db=db,
                conv=conv,
                shipment=shipment,
                reply=reply,
                lang=lang,
                timeline_type="BRAND_ACTION_DISABLED",
                timeline_summary=f"Blocked disabled brand action '{action}' before TMS execution",
            )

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
            logger.warning(
                "Validation blocked action %s on %s: %s",
                action,
                shipment.awb,
                sanitize_exception_message(exc),
            )
            conv.state = ConversationState.ACTION_FAILED
            reply = render_message(
                lang,
                "escalate_ops",
                brand_templates=policy.templates,
                brand=shipment.brand,
                awb=shipment.awb,
            )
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
            reply = render_message(
                lang,
                "escalate_ops",
                brand_templates=policy.templates,
                brand=shipment.brand,
                awb=shipment.awb,
            )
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
            reply = render_message(
                lang, "action_ambiguous", brand_templates=policy.templates, awb=shipment.awb
            )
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
        reply = render_message(lang, resolved_key, brand_templates=policy.templates, **reply_params)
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
        out_status = self._current_outbound_delivery_status()
        conv.last_outbound_at = self._clock.now()
        conv.cost_inr += self._compute_msg_cost(1, delivery_status=out_status)
        db.add(
            Message(
                conversation_id=conv.id,
                sender=MessageSender.AGENT,
                content=safe_reply,
                language=lang,
                redacted_summary=timeline_summary,
                provider_name=self._messaging.provider_name,
                delivery_status=out_status,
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
        """Enforce the strict global <=1 reminder limit (or brand 0-reminder policy)."""
        conv = db.scalar(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
        if conv is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        shipment = db.get(Shipment, conv.shipment_id)
        assert shipment is not None

        if (
            conv.human_takeover
            or shipment.opted_out
            or self.is_customer_opted_out(db, shipment.customer_phone_hash)
            or conv.state
            in {
                ConversationState.RESOLVED,
                ConversationState.CLOSED,
                ConversationState.OPTED_OUT,
                ConversationState.HUMAN_REVIEW,
            }
        ):
            return ReminderOutput(
                conversation_id=conv.id,
                state=conv.state,
                reminder_sent=False,
                handed_to_ops=False,
            )

        policy = self._resolve_conversation_policy(db, conv, shipment.brand)
        max_reminders = min(1, policy.reminder_policy.max_reminders)

        now = self._clock.now()
        lang = conv.detected_language or policy.default_language
        if conv.reminder_count < max_reminders:
            out_status = self._current_outbound_delivery_status()
            conv.reminder_count = 1
            conv.reminder_sent_at = now
            conv.last_outbound_at = now
            conv.cost_inr += self._compute_msg_cost(1, delivery_status=out_status)
            msg = render_message(
                lang,
                "reminder",
                brand_templates=policy.templates,
                brand=shipment.brand,
                awb=shipment.awb,
            )
            db.add(
                Message(
                    conversation_id=conv.id,
                    sender=MessageSender.AGENT,
                    content=msg,
                    language=lang,
                    redacted_summary="One-time non-response reminder",
                    provider_name=self._messaging.provider_name,
                    delivery_status=out_status,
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
                summary="Customer did not reply within reminder limit; handed over to operations",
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
