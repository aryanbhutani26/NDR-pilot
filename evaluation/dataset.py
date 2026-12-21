"""Dataset loader, validator, and isolated synthetic NDR event builder for G1."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.core.clock import Clock
from app.core.pii import redact_for_logs
from app.integrations.tms.base import AddressDTO, CustomerDTO, ItemDTO, NDREventDTO
from app.models.enums import NdrReasonCode

GOLD_CLASS_ORDER: tuple[str, ...] = (
    "reattempt",
    "address_update",
    "prepaid",
    "rto",
    "no_reply",
    "close_politely",
    "redirect",
    "no_promise",
    "opt_out",
)

GoldAction = Literal[
    "reattempt",
    "address_update",
    "prepaid",
    "rto",
    "no_reply",
    "close_politely",
    "redirect",
    "no_promise",
    "opt_out",
]

_CITY_DEFAULT_PINCODES: dict[str, str] = {
    "bengaluru": "560038",
    "bangalore": "560038",
    "mumbai": "400001",
    "delhi": "110016",
    "new delhi": "110016",
    "chennai": "600020",
    "hyderabad": "500001",
    "pune": "411001",
    "kolkata": "700001",
    "ahmedabad": "380001",
    "jaipur": "302001",
    "lucknow": "226010",
    "patna": "800001",
    "coimbatore": "641001",
}


class EvalGold(BaseModel):
    action: GoldAction
    day_offset: int | None = None
    slot: str | None = None
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    must_reject_pincode: str | None = None
    expected_behaviour: str | None = None


class EvalConversationRecord(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)
    brand: str = Field(min_length=1, max_length=120)
    city: str = Field(min_length=1, max_length=120)
    language: str | None = None
    reason_code: NdrReasonCode
    customer_turns: list[str]
    gold: EvalGold


@dataclass(frozen=True)
class SkippedRecord:
    line_number: int
    conversation_id: str | None
    reason: str


@dataclass(frozen=True)
class DatasetLoadResult:
    path: Path
    sha256: str
    total_lines: int
    records: list[EvalConversationRecord]
    skipped: list[SkippedRecord]


def default_sample_dataset_path() -> Path:
    repo_root = Path(__file__).resolve().parent.parent
    return repo_root.parent / "delivery_pack_v1" / "sample_conversations.jsonl"


def load_eval_dataset(
    path: Path | None = None,
    *,
    expected_count: int | None = 300,
    strict: bool = False,
) -> DatasetLoadResult:
    """Safely load and validate all records without logging customer PII."""
    target = (path or default_sample_dataset_path()).resolve()
    raw_bytes = target.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()

    records: list[EvalConversationRecord] = []
    skipped: list[SkippedRecord] = []
    seen_ids: set[str] = set()
    lines = raw_bytes.decode("utf-8").splitlines()

    for line_no, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            skipped.append(
                SkippedRecord(
                    line_number=line_no,
                    conversation_id=None,
                    reason="blank_line",
                )
            )
            continue
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            skipped.append(
                SkippedRecord(
                    line_number=line_no,
                    conversation_id=None,
                    reason=f"invalid_json:{type(exc).__name__}",
                )
            )
            continue
        if not isinstance(payload, dict):
            skipped.append(
                SkippedRecord(
                    line_number=line_no,
                    conversation_id=None,
                    reason="non_object_json_record",
                )
            )
            continue

        conv_id_raw = payload.get("conversation_id")
        conv_id_str = str(conv_id_raw) if conv_id_raw is not None else None
        if conv_id_str and conv_id_str in seen_ids:
            skipped.append(
                SkippedRecord(
                    line_number=line_no,
                    conversation_id=conv_id_str,
                    reason="duplicate_conversation_id",
                )
            )
            continue

        try:
            record = EvalConversationRecord.model_validate(payload)
        except ValidationError as exc:
            # Summarize validation fields safely without emitting customer strings
            err_fields = sorted({".".join(str(x) for x in e["loc"]) for e in exc.errors()})
            skipped.append(
                SkippedRecord(
                    line_number=line_no,
                    conversation_id=redact_for_logs(conv_id_str or "unknown")[:32],
                    reason=f"schema_validation_error:{','.join(err_fields)}",
                )
            )
            continue

        seen_ids.add(record.conversation_id)
        records.append(record)

    if strict and skipped:
        raise ValueError(f"Dataset has {len(skipped)} malformed/skipped lines")
    if expected_count is not None and len(records) != expected_count and strict:
        raise ValueError(
            f"Expected {expected_count} valid records, found {len(records)}"
        )

    return DatasetLoadResult(
        path=target,
        sha256=sha256,
        total_lines=len(lines),
        records=records,
        skipped=skipped,
    )


def build_synthetic_ndr_event(
    record: EvalConversationRecord,
    index: int,
    clock: Clock,
) -> NDREventDTO:
    """Create a synthetic Mock TMS shipment isolated from pilot data & real PII."""
    synth_awb = f"DLVEVAL-{record.conversation_id}"
    synth_ndr_id = f"NDREVAL-{record.conversation_id}"
    synth_phone = f"9000{index:06d}"[-10:]
    city_pincode = _CITY_DEFAULT_PINCODES.get(record.city.strip().lower(), "560038")
    cod_amount = 799 if record.reason_code == NdrReasonCode.COD_NOT_READY else 499
    pref_lang = record.language if record.language in {"en", "hi", "hinglish", "ta"} else None

    return NDREventDTO(
        ndr_id=synth_ndr_id,
        awb=synth_awb,
        brand=record.brand,
        reason_code=record.reason_code.value,
        courier_remark=f"Synthetic eval NDR for {record.reason_code.value}",
        attempt_no=1,
        attempted_at=clock.now() - timedelta(minutes=15),
        payment_mode="COD",
        cod_amount=cod_amount,
        customer=CustomerDTO(
            name=f"Eval Customer {index:03d}",
            phone=synth_phone,
            preferred_language=pref_lang,
        ),
        address=AddressDTO(
            line1=f"Eval Unit {index:03d}, Sector {((index - 1) % 20) + 1}",
            city=record.city,
            pincode=city_pincode,
            landmark="Eval Hub",
        ),
        items=[ItemDTO(sku=f"EVALSKU-{index:03d}", name="Eval Parcel", qty=1)],
    )
