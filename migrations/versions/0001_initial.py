"""Create leads and email_logs.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

lead_source = postgresql.ENUM("chat", "form", name="lead_source", create_type=False)
lead_status = postgresql.ENUM("new", "contacted", "qualified", "closed", name="lead_status", create_type=False)
email_log_status = postgresql.ENUM("sent", "failed", "skipped", name="email_log_status", create_type=False)


def upgrade() -> None:
    bind = op.get_bind()
    lead_source.create(bind, checkfirst=True)
    lead_status.create(bind, checkfirst=True)
    email_log_status.create(bind, checkfirst=True)
    op.create_table(
        "leads",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("source", lead_source, nullable=False),
        sa.Column("status", lead_status, server_default="new", nullable=False),
        sa.Column("consent", sa.Boolean(), nullable=False),
        sa.Column("ip_hash", sa.String(length=64), nullable=False),
        sa.Column("transcript_excerpt", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("char_length(message) <= 2000", name="ck_leads_message_max_length"),
    )
    op.create_index("ix_leads_email_created_at", "leads", ["email", "created_at"])
    op.create_index("ix_leads_status", "leads", ["status"])
    op.create_table(
        "email_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("provider", sa.String(length=100), nullable=False),
        sa.Column("recipient", sa.String(length=254), nullable=False),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("status", email_log_status, nullable=False),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("provider_message_id", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["lead_id"], ["leads.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_email_logs_created_at", "email_logs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_email_logs_created_at", table_name="email_logs")
    op.drop_table("email_logs")
    op.drop_index("ix_leads_status", table_name="leads")
    op.drop_index("ix_leads_email_created_at", table_name="leads")
    op.drop_table("leads")
    email_log_status.drop(op.get_bind(), checkfirst=True)
    lead_status.drop(op.get_bind(), checkfirst=True)
    lead_source.drop(op.get_bind(), checkfirst=True)
