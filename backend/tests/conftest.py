import os
from collections.abc import Generator
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

# Force deterministic offline providers in pytest regardless of local .env settings
os.environ["TMS_MODE"] = "mock"
os.environ["LLM_MODE"] = "mock"
os.environ["MESSAGING_MODE"] = "db_only"
os.environ["ENABLE_EVAL_API"] = "false"

from app.core.clock import IST, FrozenClock
from app.core.config import get_settings
from app.core.database import Base
from app.integrations.tms.base import AddressDTO, CustomerDTO, ItemDTO, NDREventDTO
from app.models import entities  # noqa: F401

get_settings.cache_clear()


@pytest.fixture(scope="session")
def test_engine():
    settings = get_settings()
    engine = create_engine(settings.test_database_url, pool_pre_ping=True, future=True)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield engine
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture()
def db_session(test_engine) -> Generator[Session, None, None]:
    TestingSession = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        with test_engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE TABLE audit_logs, shipment_timeline, tms_operations, "
                    "outreach_jobs, customer_opt_outs, polling_checkpoints, "
                    "messages, conversations, ndr_events, shipments, brand_configs "
                    "RESTART IDENTITY CASCADE"
                )
            )


@pytest.fixture()
def frozen_monday_clock() -> FrozenClock:
    # 2026-12-21 is a Monday in Asia/Kolkata
    return FrozenClock(datetime(2026, 12, 21, 10, 0, 0, tzinfo=IST))


@pytest.fixture()
def sample_ndr_events() -> list[NDREventDTO]:
    return [
        NDREventDTO(
            ndr_id="NDRTEST001",
            awb="DLVTEST1001",
            brand="Bewakoof",
            reason_code="CUSTOMER_NOT_REACHABLE",
            courier_remark="Phone switched off",
            attempt_no=1,
            attempted_at=datetime(2026, 12, 21, 9, 0, 0, tzinfo=IST),
            payment_mode="COD",
            cod_amount=599,
            customer=CustomerDTO(name="Test User", phone="9876543210", preferred_language="en"),
            address=AddressDTO(line1="12 MG Road", city="Bengaluru", pincode="560038"),
            items=[ItemDTO(sku="SKU1", name="T-shirt", qty=1)],
        ),
        NDREventDTO(
            ndr_id="NDRTEST002",
            awb="DLVTEST1002",
            brand="boAt",
            reason_code="ADDRESS_ISSUE",
            courier_remark="Pincode mismatch",
            attempt_no=1,
            attempted_at=datetime(2026, 12, 21, 9, 15, 0, tzinfo=IST),
            payment_mode="COD",
            cod_amount=999,
            customer=CustomerDTO(name="Another User", phone="9123456789", preferred_language="hi"),
            address=AddressDTO(line1="44 Civil Lines", city="Delhi", pincode="110016"),
            items=[ItemDTO(sku="SKU2", name="Earbuds", qty=1)],
        ),
        NDREventDTO(
            ndr_id="NDRTEST003",
            awb="DLVTEST1003",
            brand="Plum",
            reason_code="COD_NOT_READY",
            courier_remark="Customer did not have cash",
            attempt_no=2,
            attempted_at=datetime(2026, 12, 21, 9, 30, 0, tzinfo=IST),
            payment_mode="COD",
            cod_amount=749,
            customer=CustomerDTO(name="Third User", phone="9988776655", preferred_language="ta"),
            address=AddressDTO(line1="88 Anna Salai", city="Chennai", pincode="600020"),
            items=[ItemDTO(sku="SKU3", name="Face wash", qty=1)],
        ),
    ]


@pytest.fixture()
def dataset_path() -> Path:
    return Path(__file__).resolve().parents[2].parent / "delivery_pack_v1" / "ndr_events.jsonl"
