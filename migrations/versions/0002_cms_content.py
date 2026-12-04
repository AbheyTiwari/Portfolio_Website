"""Add CMS content and database-backed media.

Revision ID: 0002_cms_content
Revises: 0001_initial
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_cms_content"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _content_table(name: str, extra: list[sa.Column] | None = None) -> None:
    columns = [
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("slug", sa.String(80), nullable=False, unique=True),
        sa.Column("title", sa.String(160), nullable=False),
    ]
    columns.extend(extra or [])
    columns.extend([
        sa.Column("published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ])
    op.create_table(name, *columns)


def upgrade() -> None:
    op.create_table(
        "site_settings",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(120), nullable=False, server_default=""),
        sa.Column("title", sa.String(160), nullable=False, server_default=""),
        sa.Column("tagline", sa.String(240), nullable=False, server_default=""),
        sa.Column("meta_description", sa.String(320), nullable=False, server_default=""),
        sa.Column("canonical_base_url", sa.String(500), nullable=False, server_default=""),
        sa.Column("og_image_group_id", sa.Uuid(), nullable=True),
        sa.Column("og_image_alt", sa.String(240), nullable=False, server_default=""),
        sa.Column("availability_text", sa.String(240), nullable=False, server_default=""),
        sa.Column("contact_email", sa.String(254), nullable=False, server_default=""),
        sa.Column("contact_phone", sa.String(40), nullable=False, server_default=""),
        sa.Column("contact_links", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("resume_path", sa.String(300), nullable=False, server_default=""),
        sa.Column("knowledge_extra", sa.Text(), nullable=False, server_default=""),
        sa.Column("content_version", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint("id = 1", name="ck_site_settings_singleton_id"),
    )
    _content_table("projects", [
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("image_label", sa.String(240), nullable=False, server_default=""),
        sa.Column("image_placeholder", sa.String(240), nullable=False, server_default=""),
        sa.Column("image_group_id", sa.Uuid(), nullable=True),
        sa.Column("image_alt", sa.String(240), nullable=False, server_default=""),
        sa.Column("url", sa.String(500), nullable=False, server_default=""),
        sa.Column("tags", sa.JSON(), nullable=False, server_default="[]"),
    ])
    _content_table("experience_entries", [
        sa.Column("organization", sa.String(160), nullable=False, server_default=""),
        sa.Column("period", sa.String(120), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("tags", sa.JSON(), nullable=False, server_default="[]"),
    ])
    _content_table("skill_groups", [
        sa.Column("skills", sa.JSON(), nullable=False, server_default="[]"),
    ])
    _content_table("awards", [
        sa.Column("organization", sa.String(160), nullable=False, server_default=""),
        sa.Column("period", sa.String(120), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("tags", sa.JSON(), nullable=False, server_default="[]"),
    ])
    op.create_table(
        "media_assets",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("mime", sa.String(80), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_media_assets_group_id", "media_assets", ["group_id"])
    op.create_index("ix_media_assets_sha256", "media_assets", ["sha256"])
    op.create_index("uq_media_assets_group_width", "media_assets", ["group_id", "width"], unique=True)
    op.create_table(
        "admin_audit_logs",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("actor", sa.String(120), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("entity_type", sa.String(80), nullable=False),
        sa.Column("entity_id", sa.String(80), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_admin_audit_logs_created_at", "admin_audit_logs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_admin_audit_logs_created_at", table_name="admin_audit_logs")
    op.drop_table("admin_audit_logs")
    op.drop_index("ix_media_assets_sha256", table_name="media_assets")
    op.drop_index("uq_media_assets_group_width", table_name="media_assets")
    op.drop_index("ix_media_assets_group_id", table_name="media_assets")
    op.drop_table("media_assets")
    op.drop_table("awards")
    op.drop_table("skill_groups")
    op.drop_table("experience_entries")
    op.drop_table("projects")
    op.drop_table("site_settings")
