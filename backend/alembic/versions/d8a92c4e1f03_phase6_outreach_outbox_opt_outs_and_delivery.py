"""phase6 outreach outbox global opt outs and delivery status

Revision ID: d8a92c4e1f03
Revises: b06086f9b1bc
Create Date: 2026-12-22 17:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8a92c4e1f03"
down_revision: str | None = "b06086f9b1bc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "customer_opt_outs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("customer_phone_hash", sa.String(length=64), nullable=False),
        sa.Column("source_awb", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=128), nullable=False, server_default="CUSTOMER_STOP"),
        sa.Column("tms_operation_ref", sa.String(length=128), nullable=True),
        sa.Column(
            "opted_out_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_customer_opt_outs_customer_phone_hash"),
        "customer_opt_outs",
        ["customer_phone_hash"],
        unique=True,
    )

    op.create_table(
        "outreach_jobs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("shipment_id", sa.UUID(), nullable=False),
        sa.Column("ndr_event_id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("brand", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="PENDING"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(length=128), nullable=True),
        sa.Column("lock_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_name", sa.String(length=64), nullable=True),
        sa.Column("provider_message_id", sa.String(length=128), nullable=True),
        sa.Column("delivery_status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("skip_reason", sa.String(length=128), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["ndr_event_id"], ["ndr_events.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["shipment_id"], ["shipments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_outreach_jobs_awb"), "outreach_jobs", ["awb"], unique=False)
    op.create_index(op.f("ix_outreach_jobs_brand"), "outreach_jobs", ["brand"], unique=False)
    op.create_index(
        op.f("ix_outreach_jobs_conversation_id"),
        "outreach_jobs",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_outreach_jobs_idempotency_key"),
        "outreach_jobs",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_outreach_jobs_lock_expires_at"),
        "outreach_jobs",
        ["lock_expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_outreach_jobs_ndr_event_id"), "outreach_jobs", ["ndr_event_id"], unique=True
    )
    op.create_index(
        op.f("ix_outreach_jobs_next_attempt_at"),
        "outreach_jobs",
        ["next_attempt_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_outreach_jobs_provider_message_id"),
        "outreach_jobs",
        ["provider_message_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_outreach_jobs_shipment_id"), "outreach_jobs", ["shipment_id"], unique=False
    )
    op.create_index(op.f("ix_outreach_jobs_status"), "outreach_jobs", ["status"], unique=False)

    op.add_column("messages", sa.Column("provider_name", sa.String(length=64), nullable=True))
    op.add_column(
        "messages", sa.Column("provider_message_id", sa.String(length=128), nullable=True)
    )
    op.add_column(
        "messages",
        sa.Column("delivery_status", sa.String(length=32), nullable=False, server_default="DB_ONLY"),
    )
    op.add_column("messages", sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "messages", sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        op.f("ix_messages_provider_message_id"),
        "messages",
        ["provider_message_id"],
        unique=False,
    )

    op.create_index(
        "uq_conversations_non_eval_ndr_event",
        "conversations",
        ["ndr_event_id"],
        unique=True,
        postgresql_where=sa.text("is_eval = false"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_conversations_non_eval_ndr_event",
        table_name="conversations",
        postgresql_where=sa.text("is_eval = false"),
    )
    op.drop_index(op.f("ix_messages_provider_message_id"), table_name="messages")
    op.drop_column("messages", "delivered_at")
    op.drop_column("messages", "accepted_at")
    op.drop_column("messages", "delivery_status")
    op.drop_column("messages", "provider_message_id")
    op.drop_column("messages", "provider_name")

    op.drop_index(op.f("ix_outreach_jobs_status"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_shipment_id"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_provider_message_id"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_next_attempt_at"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_ndr_event_id"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_lock_expires_at"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_idempotency_key"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_conversation_id"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_brand"), table_name="outreach_jobs")
    op.drop_index(op.f("ix_outreach_jobs_awb"), table_name="outreach_jobs")
    op.drop_table("outreach_jobs")

    op.drop_index(
        op.f("ix_customer_opt_outs_customer_phone_hash"), table_name="customer_opt_outs"
    )
    op.drop_table("customer_opt_outs")
