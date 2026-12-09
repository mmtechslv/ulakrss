"""Initial UlakRSS schema with dual-DB FTS structures.

Revision ID: 0001_initial_schema
Revises: None
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from ulakrss.db.types import JSONBVariant, UTCDateTime

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Identity, Access & Global Admin AI Governance
    op.create_table(
        "global_ai_configs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=True),
        sa.Column("encrypted_api_key", sa.Text(), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_global_ai_configs"),
    )

    op.create_table(
        "ai_groups",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("ai_config_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("tagging_method", sa.String(length=32), nullable=False, server_default="inherit"),
        sa.Column("tagging_ai_config_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("tagging_model_override", sa.String(length=128), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["ai_config_id"],
            ["global_ai_configs.id"],
            name="fk_ai_groups_ai_config_id_global_ai_configs",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["tagging_ai_config_id"],
            ["global_ai_configs.id"],
            name="fk_ai_groups_tagging_ai_config_id_global_ai_configs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_groups"),
        sa.UniqueConstraint("name", name="uq_ai_groups_name"),
    )

    op.create_table(
        "system_settings",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("default_global_ai_config_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("tagging_method", sa.String(length=32), nullable=False, server_default="yake"),
        sa.Column("tagging_ai_config_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("tagging_model_override", sa.String(length=128), nullable=True),
        sa.Column("tagging_max_tags", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["default_global_ai_config_id"],
            ["global_ai_configs.id"],
            name="fk_system_settings_default_global_ai_config_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["tagging_ai_config_id"],
            ["global_ai_configs.id"],
            name="fk_system_settings_tagging_ai_config_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_system_settings"),
    )

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("oidc_issuer", sa.String(length=512), nullable=False),
        sa.Column("oidc_sub", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="user"),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("last_login_at", UTCDateTime(), nullable=True),
        sa.Column(
            "ai_managed_by_admin", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("ai_group_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("tagging_method", sa.String(length=32), nullable=False, server_default="default"),
        sa.Column("tagging_ai_config_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("tagging_model_override", sa.String(length=128), nullable=True),
        sa.Column("tagging_max_tags", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["ai_group_id"],
            ["ai_groups.id"],
            name="fk_users_ai_group_id_ai_groups",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("oidc_issuer", "oidc_sub", name="uq_users_oidc_identity"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=False)
    op.create_index("ix_users_ai_group_id", "users", ["ai_group_id"], unique=False)

    op.create_table(
        "user_api_tokens",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes", JSONBVariant, nullable=False),
        sa.Column("last_used_at", UTCDateTime(), nullable=True),
        sa.Column("expires_at", UTCDateTime(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_user_api_tokens_user_id_users", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_api_tokens"),
    )
    op.create_index("ix_user_api_tokens_user_id", "user_api_tokens", ["user_id"], unique=False)
    op.create_index("ix_user_api_tokens_token_hash", "user_api_tokens", ["token_hash"], unique=True)

    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("family_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("revoked_at", UTCDateTime(), nullable=True),
        sa.Column("replaced_by_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_refresh_tokens_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_refresh_tokens"),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"], unique=False)
    op.create_index("ix_refresh_tokens_family_id", "refresh_tokens", ["family_id"], unique=False)
    op.create_index("ix_refresh_tokens_token_hash", "refresh_tokens", ["token_hash"], unique=True)

    op.create_table(
        "user_ai_configs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=True),
        sa.Column("encrypted_api_key", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_user_ai_configs_user_id_users", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_ai_configs"),
    )
    op.create_index("ix_user_ai_configs_user_id", "user_ai_configs", ["user_id"], unique=False)

    # 2. RSS Ingestion & Reading
    op.create_table(
        "feeds",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("site_url", sa.String(length=2048), nullable=True),
        sa.Column("etag", sa.String(length=512), nullable=True),
        sa.Column("last_modified", sa.String(length=128), nullable=True),
        sa.Column("last_fetched_at", UTCDateTime(), nullable=True),
        sa.Column("next_fetch_at", UTCDateTime(), nullable=False),
        sa.Column("fetch_locked_until", UTCDateTime(), nullable=True),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_feeds"),
        sa.UniqueConstraint("url", name="uq_feeds_url"),
    )
    op.create_index("ix_feeds_next_fetch_at", "feeds", ["next_fetch_at"], unique=False)

    op.create_table(
        "entries",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("feed_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("guid", sa.String(length=1024), nullable=False),
        sa.Column("title", sa.String(length=1024), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=True),
        sa.Column("author", sa.String(length=255), nullable=True),
        sa.Column("content_html", sa.Text(), nullable=False, server_default=""),
        sa.Column("content_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("tags", JSONBVariant, nullable=False),
        sa.Column("published_at", UTCDateTime(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["feed_id"], ["feeds.id"], name="fk_entries_feed_id_feeds", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_entries"),
        sa.UniqueConstraint("feed_id", "guid", name="uq_entries_feed_guid"),
    )
    op.create_index("ix_entries_feed_id", "entries", ["feed_id"], unique=False)
    op.create_index("ix_entries_published_at_id", "entries", ["published_at", "id"], unique=False)

    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("feed_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("custom_title", sa.String(length=512), nullable=True),
        sa.Column("category", sa.String(length=128), nullable=True),
        sa.Column(
            "auto_archive_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_subscriptions_user_id_users", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["feed_id"], ["feeds.id"], name="fk_subscriptions_feed_id_feeds", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_subscriptions"),
        sa.UniqueConstraint("user_id", "feed_id", name="uq_subscriptions_user_feed"),
    )
    op.create_index("ix_subscriptions_user_id", "subscriptions", ["user_id"], unique=False)
    op.create_index("ix_subscriptions_feed_id", "subscriptions", ["feed_id"], unique=False)
    op.create_index("ix_subscriptions_category", "subscriptions", ["category"], unique=False)

    op.create_table(
        "user_entry_states",
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("entry_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_starred", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("ai_tags", JSONBVariant, nullable=True),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_user_entry_states_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["entry_id"],
            ["entries.id"],
            name="fk_user_entry_states_entry_id_entries",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "entry_id", name="pk_user_entry_states"),
    )

    # 3. AI Smart Dashboards & Snapshots
    op.create_table(
        "dashboards",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("feed_ids", JSONBVariant, nullable=True),
        sa.Column("timeframe_days", sa.Integer(), nullable=False, server_default="7"),
        sa.Column(
            "auto_schedule_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("schedule_cron", sa.String(length=128), nullable=True),
        sa.Column("max_archived_snapshots", sa.Integer(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_dashboards_user_id_users", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_dashboards"),
    )
    op.create_index("ix_dashboards_user_id", "dashboards", ["user_id"], unique=False)

    op.create_table(
        "dashboard_snapshots",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dashboard_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("period_start", UTCDateTime(), nullable=False),
        sa.Column("period_end", UTCDateTime(), nullable=False),
        sa.Column("scheduled_for", UTCDateTime(), nullable=True),
        sa.Column("trigger_type", sa.String(length=32), nullable=False, server_default="on_demand"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("claim_token", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("claimed_at", UTCDateTime(), nullable=True),
        sa.Column("lease_expires_at", UTCDateTime(), nullable=True),
        sa.Column("content_json", JSONBVariant, nullable=True),
        sa.Column("source_entry_ids", JSONBVariant, nullable=True),
        sa.Column("model_used", sa.String(length=128), nullable=True),
        sa.Column("token_usage", JSONBVariant, nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["dashboard_id"],
            ["dashboards.id"],
            name="fk_dashboard_snapshots_dashboard_id_dashboards",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_dashboard_snapshots"),
        sa.UniqueConstraint(
            "dashboard_id",
            "scheduled_for",
            name="uq_dashboard_snapshots_dashboard_scheduled_for",
        ),
    )
    op.create_index(
        "ix_dashboard_snapshots_dashboard_id",
        "dashboard_snapshots",
        ["dashboard_id"],
        unique=False,
    )
    op.create_index(
        "ix_dashboard_snapshots_status_created",
        "dashboard_snapshots",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_dashboard_snapshots_status_lease",
        "dashboard_snapshots",
        ["status", "lease_expires_at"],
        unique=False,
    )

    # 4. Web Page Archiving
    op.create_table(
        "entry_archives",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("entry_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("format", sa.String(length=16), nullable=False, server_default="pdf"),
        sa.Column(
            "storage_backend", sa.String(length=32), nullable=False, server_default="filesystem"
        ),
        sa.Column("storage_key", sa.String(length=1024), nullable=True),
        sa.Column("file_size_bytes", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("claim_token", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("claimed_at", UTCDateTime(), nullable=True),
        sa.Column("lease_expires_at", UTCDateTime(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["entry_id"],
            ["entries.id"],
            name="fk_entry_archives_entry_id_entries",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_entry_archives"),
        sa.UniqueConstraint("entry_id", "format", name="uq_entry_archives_entry_format"),
    )
    op.create_index("ix_entry_archives_entry_id", "entry_archives", ["entry_id"], unique=False)
    op.create_index(
        "ix_entry_archives_status_lease",
        "entry_archives",
        ["status", "lease_expires_at"],
        unique=False,
    )

    # 5. Dialect-specific Full-Text Search (Rule 4 from docs/SPEC.md)
    dialect_name = op.get_bind().dialect.name
    if dialect_name == "sqlite":
        op.execute(
            sa.text(
                """
                CREATE VIRTUAL TABLE entries_fts USING fts5(
                    entry_id UNINDEXED,
                    title,
                    content_text,
                    author,
                    tokenize = 'porter unicode61'
                )
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER entries_fts_ai AFTER INSERT ON entries BEGIN
                    INSERT INTO entries_fts(entry_id, title, content_text, author)
                    VALUES (NEW.id, NEW.title, NEW.content_text, COALESCE(NEW.author, ''));
                END
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER entries_fts_ad AFTER DELETE ON entries BEGIN
                    DELETE FROM entries_fts WHERE entry_id = OLD.id;
                END
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER entries_fts_au
                AFTER UPDATE OF title, content_text, author ON entries BEGIN
                    DELETE FROM entries_fts WHERE entry_id = OLD.id;
                    INSERT INTO entries_fts(entry_id, title, content_text, author)
                    VALUES (NEW.id, NEW.title, NEW.content_text, COALESCE(NEW.author, ''));
                END
                """
            )
        )
    elif dialect_name == "postgresql":
        op.execute(
            sa.text(
                """
                CREATE INDEX ix_entries_fts_gin ON entries USING GIN (
                    to_tsvector(
                        'simple',
                        coalesce(title, '') || ' ' ||
                        coalesce(content_text, '') || ' ' ||
                        coalesce(author, '')
                    )
                )
                """
            )
        )


def downgrade() -> None:
    dialect_name = op.get_bind().dialect.name
    if dialect_name == "sqlite":
        op.execute(sa.text("DROP TRIGGER IF EXISTS entries_fts_au"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS entries_fts_ad"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS entries_fts_ai"))
        op.execute(sa.text("DROP TABLE IF EXISTS entries_fts"))
    elif dialect_name == "postgresql":
        op.execute(sa.text("DROP INDEX IF EXISTS ix_entries_fts_gin"))

    op.drop_table("entry_archives")
    op.drop_table("dashboard_snapshots")
    op.drop_table("dashboards")
    op.drop_table("user_entry_states")
    op.drop_table("subscriptions")
    op.drop_table("entries")
    op.drop_table("feeds")
    op.drop_table("user_ai_configs")
    op.drop_table("refresh_tokens")
    op.drop_table("user_api_tokens")
    op.drop_table("users")
    op.drop_table("system_settings")
    op.drop_table("ai_groups")
    op.drop_table("global_ai_configs")
