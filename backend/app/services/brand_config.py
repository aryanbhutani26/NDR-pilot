import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.pii import redact_text
from app.models.entities import BrandConfig

logger = get_logger(__name__)

PILOT_BRAND_NAMES: tuple[str, ...] = (
    "Bewakoof",
    "Bombay Shaving Co",
    "Lenskart Lite",
    "Mamaearth",
    "Plum",
    "Snitch",
    "Sugar Cosmetics",
    "The Souled Store",
    "Wakefit",
    "boAt",
)

SupportedLang = Literal["en", "hi", "hinglish", "ta"]
AllowedAction = Literal["reattempt", "address_update", "prepaid", "rto", "opt_out"]
TransactionalAction = Literal["reattempt", "address_update", "prepaid", "rto"]

_FORBIDDEN_TEMPLATE_RE = re.compile(
    r"(?:\b(?:discount|cashback|free\s+delivery|refund|waive|coupon)\b|"
    r"\d+\s*%\s*(?:off|discount)|छूट|रिफंड|मुफ्त|தள்ளுபடி|பணம்\s*திரும்ப)",
    re.I,
)


class BrandPolicyValidationError(ValueError):
    """Raised when a brand configuration violates schema or global safety invariants."""


class EscalationRulesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_invalid_date_attempts: int = Field(default=2, ge=1, le=2)
    max_invalid_pincode_attempts: int = Field(default=3, ge=1, le=3)
    escalate_on_disabled_action: bool = True
    escalate_on_unsupported_language: bool = False


class ReminderPolicyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Global safety invariant: never allow > 1 reminder per conversation
    max_reminders: int = Field(default=1, ge=0, le=1)
    silence_minutes: int = Field(default=15, ge=5, le=120)


class BrandRestrictionsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Global non-negotiable rules that no brand config can relax
    allow_discounts: Literal[False] = False
    allow_refunds: Literal[False] = False
    allow_free_delivery: Literal[False] = False
    require_confirmation: Literal[True] = True
    allow_sunday_delivery: Literal[False] = False
    max_reattempt_days_ahead: Literal[3] = 3


class ResolvedBrandPolicy(BaseModel):
    """Validated, immutable brand policy snapshot bound to a conversation at start."""

    model_config = ConfigDict(extra="forbid")

    brand_name: str = Field(min_length=1, max_length=128)
    policy_version: int = Field(default=1, ge=1)
    resolution_source: str = "db_brand"
    tone: Literal["empathetic_concise", "formal_concise", "friendly_concise"] = (
        "empathetic_concise"
    )
    default_language: SupportedLang = "en"
    supported_languages: list[SupportedLang] = Field(
        default_factory=lambda: ["en", "hi", "hinglish", "ta"], min_length=1
    )
    enabled_actions: list[AllowedAction] = Field(
        default_factory=lambda: ["reattempt", "address_update", "prepaid", "rto", "opt_out"]
    )
    templates: dict[str, dict[SupportedLang, str]] = Field(default_factory=dict)
    escalation_rules: EscalationRulesConfig = Field(default_factory=EscalationRulesConfig)
    reminder_policy: ReminderPolicyConfig = Field(default_factory=ReminderPolicyConfig)
    restrictions: BrandRestrictionsConfig = Field(default_factory=BrandRestrictionsConfig)

    @model_validator(mode="after")
    def _validate_policy_invariants(self) -> "ResolvedBrandPolicy":
        if self.default_language not in self.supported_languages:
            raise ValueError(
                f"default_language '{self.default_language}' must be in supported_languages"
            )
        # Global invariant: STOP / opt_out can never be disabled by any brand
        if "opt_out" not in self.enabled_actions:
            self.enabled_actions = [*self.enabled_actions, "opt_out"]

        for tmpl_key, per_lang in self.templates.items():
            for lang, text in per_lang.items():
                if _FORBIDDEN_TEMPLATE_RE.search(text):
                    raise ValueError(
                        f"Template '{tmpl_key}.{lang}' violates global no-promise safety rule"
                    )
                if redact_text(text) != text:
                    raise ValueError(
                        f"Template '{tmpl_key}.{lang}' must not contain PII or secret literals"
                    )
        return self

    def is_action_enabled(self, action: str) -> bool:
        if action == "opt_out":
            return True
        return action in self.enabled_actions

    def is_language_supported(self, language: str) -> bool:
        return language in self.supported_languages

    def supported_transactional_actions(self) -> list[str]:
        return [a for a in self.enabled_actions if a != "opt_out"]


def build_conservative_default_policy(brand_name: str) -> ResolvedBrandPolicy:
    """Conservative pilot default when a brand is not yet seeded."""
    return ResolvedBrandPolicy(
        brand_name=brand_name or "Unknown",
        policy_version=1,
        resolution_source="unknown_brand_default",
        tone="empathetic_concise",
        default_language="en",
        supported_languages=["en", "hi", "hinglish", "ta"],
        enabled_actions=["reattempt", "address_update", "prepaid", "rto", "opt_out"],
    )


def build_safe_restrictive_policy(brand_name: str, reason: str) -> ResolvedBrandPolicy:
    """Restrictive fail-safe policy when stored brand config is invalid or inactive.

    Never falls back to permissive autonomous execution; only global STOP opt-out remains active,
    and all transactional requests route to operations review.
    """
    return ResolvedBrandPolicy(
        brand_name=brand_name or "Unknown",
        policy_version=1,
        resolution_source=reason,
        tone="formal_concise",
        default_language="en",
        supported_languages=["en"],
        enabled_actions=["opt_out"],
        escalation_rules=EscalationRulesConfig(
            max_invalid_date_attempts=1,
            max_invalid_pincode_attempts=1,
            escalate_on_disabled_action=True,
            escalate_on_unsupported_language=True,
        ),
        reminder_policy=ReminderPolicyConfig(max_reminders=1, silence_minutes=15),
        restrictions=BrandRestrictionsConfig(),
    )


@dataclass(frozen=True)
class SeedResult:
    created: list[str]
    preserved: list[str]


class BrandConfigService:
    """Validates, seeds, and resolves per-brand policies without overriding global safety."""

    @staticmethod
    def validate_row(row: BrandConfig) -> ResolvedBrandPolicy:
        return ResolvedBrandPolicy.model_validate(
            {
                "brand_name": row.name,
                "policy_version": row.policy_version,
                "resolution_source": "db_brand",
                "tone": row.tone,
                "default_language": row.default_language,
                "supported_languages": row.supported_languages,
                "enabled_actions": row.enabled_actions,
                "templates": row.templates or {},
                "escalation_rules": row.escalation_rules or {},
                "reminder_policy": row.reminder_policy or {},
                "restrictions": row.restrictions or {},
            }
        )

    @staticmethod
    def validate_payload(payload: dict[str, Any]) -> ResolvedBrandPolicy:
        try:
            return ResolvedBrandPolicy.model_validate(payload)
        except ValidationError as exc:
            raise BrandPolicyValidationError(f"Invalid brand policy configuration: {exc}") from exc

    def resolve_for_brand(self, db: Session, brand_name: str) -> ResolvedBrandPolicy:
        row = db.scalar(select(BrandConfig).where(BrandConfig.name == brand_name))
        if row is None:
            logger.info(
                "Brand config missing for '%s'; using conservative pilot default", brand_name
            )
            return build_conservative_default_policy(brand_name)

        if not row.active:
            logger.warning(
                "Brand config inactive for '%s'; failing safely to restrictive policy", brand_name
            )
            return build_safe_restrictive_policy(brand_name, "inactive_brand_restrictive_fallback")

        try:
            policy = self.validate_row(row)
        except ValidationError as exc:
            logger.error(
                "Invalid brand config for '%s' (%s); failing safely to restrictive policy",
                brand_name,
                type(exc).__name__,
            )
            return build_safe_restrictive_policy(brand_name, "invalid_brand_restrictive_fallback")

        logger.info(
            "Resolved brand policy: brand=%s version=%d default_lang=%s actions=%s",
            policy.brand_name,
            policy.policy_version,
            policy.default_language,
            ",".join(policy.enabled_actions),
        )
        return policy

    def upsert_brand_config(
        self,
        db: Session,
        *,
        brand_name: str,
        tone: str = "empathetic_concise",
        default_language: str = "en",
        supported_languages: list[str] | None = None,
        enabled_actions: list[str] | None = None,
        templates: dict[str, dict[str, str]] | None = None,
        escalation_rules: dict[str, Any] | None = None,
        reminder_policy: dict[str, Any] | None = None,
        restrictions: dict[str, Any] | None = None,
        active: bool = True,
    ) -> BrandConfig:
        existing = db.scalar(select(BrandConfig).where(BrandConfig.name == brand_name))
        next_version = (existing.policy_version + 1) if existing else 1
        validated = self.validate_payload(
            {
                "brand_name": brand_name,
                "policy_version": next_version,
                "tone": tone,
                "default_language": default_language,
                "supported_languages": supported_languages
                if supported_languages is not None
                else ["en", "hi", "hinglish", "ta"],
                "enabled_actions": enabled_actions
                if enabled_actions is not None
                else ["reattempt", "address_update", "prepaid", "rto", "opt_out"],
                "templates": templates or {},
                "escalation_rules": escalation_rules or {},
                "reminder_policy": reminder_policy or {},
                "restrictions": restrictions or {},
            }
        )

        if existing is None:
            row = BrandConfig(
                name=validated.brand_name,
                policy_version=validated.policy_version,
                tone=validated.tone,
                default_language=validated.default_language,
                supported_languages=list(validated.supported_languages),
                enabled_actions=list(validated.enabled_actions),
                templates=validated.templates,
                escalation_rules=validated.escalation_rules.model_dump(),
                reminder_policy=validated.reminder_policy.model_dump(),
                restrictions=validated.restrictions.model_dump(),
                active=active,
            )
            db.add(row)
        else:
            existing.policy_version = validated.policy_version
            existing.tone = validated.tone
            existing.default_language = validated.default_language
            existing.supported_languages = list(validated.supported_languages)
            existing.enabled_actions = list(validated.enabled_actions)
            existing.templates = validated.templates
            existing.escalation_rules = validated.escalation_rules.model_dump()
            existing.reminder_policy = validated.reminder_policy.model_dump()
            existing.restrictions = validated.restrictions.model_dump()
            existing.active = active
            row = existing

        db.commit()
        db.refresh(row)
        return row

    def seed_pilot_brands(
        self,
        db: Session,
        dataset_path: str | Path | None = None,
    ) -> SeedResult:
        """Idempotently seed all 10 pilot brands while preserving operator-managed updates."""
        if dataset_path is not None:
            path = Path(dataset_path)
            if not path.exists():
                raise FileNotFoundError(f"Dataset not found for brand validation: {path}")
            dataset_brands: set[str] = set()
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        dataset_brands.add(json.loads(line)["brand"])
            if dataset_brands != set(PILOT_BRAND_NAMES):
                raise ValueError(
                    f"Dataset brands {sorted(dataset_brands)} do not match "
                    f"PILOT_BRAND_NAMES {sorted(PILOT_BRAND_NAMES)}"
                )

        created: list[str] = []
        preserved: list[str] = []
        for name in PILOT_BRAND_NAMES:
            existing = db.scalar(select(BrandConfig).where(BrandConfig.name == name))
            if existing is not None:
                preserved.append(name)
                continue

            defaults = build_conservative_default_policy(name)
            db.add(
                BrandConfig(
                    name=defaults.brand_name,
                    policy_version=1,
                    tone=defaults.tone,
                    default_language=defaults.default_language,
                    supported_languages=list(defaults.supported_languages),
                    enabled_actions=list(defaults.enabled_actions),
                    templates=defaults.templates,
                    escalation_rules=defaults.escalation_rules.model_dump(),
                    reminder_policy=defaults.reminder_policy.model_dump(),
                    restrictions=defaults.restrictions.model_dump(),
                    active=True,
                )
            )
            created.append(name)

        db.commit()
        logger.info(
            "Pilot brand seed complete: created=%d preserved=%d",
            len(created),
            len(preserved),
        )
        return SeedResult(created=created, preserved=preserved)
