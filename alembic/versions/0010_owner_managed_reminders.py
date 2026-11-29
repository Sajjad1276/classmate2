"""Owner-managed class reminder events, settings and campaign history."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_owner_managed_reminders"
down_revision: Union[str, None] = "0009_group_invite_reminders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "class_reminder_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("class_id", sa.Integer(), sa.ForeignKey("classes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_type", sa.String(length=24), nullable=False, server_default="other"),
        sa.Column("title", sa.String(length=180), nullable=False),
        sa.Column("details", sa.Text(), nullable=False, server_default=""),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "ix_class_reminder_events_class_date_active",
        "class_reminder_events",
        ["class_id", "event_date", "is_active"],
    )
    op.create_index("ix_class_reminder_events_class_id", "class_reminder_events", ["class_id"])

    op.create_table(
        "class_reminder_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("class_id", sa.Integer(), sa.ForeignKey("classes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("interval_hours", sa.Integer(), nullable=False, server_default="8"),
        sa.Column("message_template", sa.Text(), nullable=False, server_default="⌯ یادآوری برنامهٔ {class_name}\\n\\n◈ برنامهٔ پیش‌رو\\n\\n{events}\\n\\nᯓ ClassMate"),
        sa.Column("send_to_group", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("send_to_private", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("next_send_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_enqueued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("class_id", name="uq_class_reminder_settings_class"),
        sa.CheckConstraint(
            "interval_hours >= 1 AND interval_hours <= 168",
            name="ck_class_reminder_interval_hours",
        ),
    )
    op.create_index("ix_class_reminder_settings_class_id", "class_reminder_settings", ["class_id"])
    op.create_index("ix_class_reminder_settings_next_send_at", "class_reminder_settings", ["next_send_at"])

    op.create_table(
        "class_reminder_campaigns",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("class_id", sa.Integer(), sa.ForeignKey("classes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("dedupe_key", sa.String(length=180), nullable=False),
        sa.Column("content_snapshot", sa.Text(), nullable=False),
        sa.Column("recipient_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("queued_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("dedupe_key", name="uq_class_reminder_campaign_dedupe"),
    )
    op.create_index(
        "ix_class_reminder_campaigns_class_created",
        "class_reminder_campaigns",
        ["class_id", "created_at"],
    )
    op.create_index("ix_class_reminder_campaigns_class_id", "class_reminder_campaigns", ["class_id"])

    # Stop the old code-generated Class 104 reminder immediately. Old pending
    # reminder_jobs must not leak out after this migration or a worker restart.
    connection = op.get_bind()
    legacy_ids = connection.execute(
        sa.text(
            "SELECT id FROM announcements "
            "WHERE title = :title"
        ),
        {"title": "◈ برنامهٔ پیش‌رو و یادآوری‌ها — کلاس دهم ۱۰۴"},
    ).scalars().all()
    if legacy_ids:
        ids_clause = sa.text(
            "UPDATE reminder_jobs SET status = 'cancelled', locked_at = NULL "
            "WHERE entity_type = 'announcement' "
            "AND entity_id IN :ids "
            "AND status IN ('pending', 'retry', 'processing')"
        ).bindparams(sa.bindparam("ids", expanding=True))
        connection.execute(ids_clause, {"ids": list(legacy_ids)})
        announcements_clause = sa.text(
            "UPDATE announcements SET is_active = FALSE WHERE id IN :ids"
        ).bindparams(sa.bindparam("ids", expanding=True))
        connection.execute(announcements_clause, {"ids": list(legacy_ids)})


def downgrade() -> None:
    op.drop_index("ix_class_reminder_campaigns_class_id", table_name="class_reminder_campaigns")
    op.drop_index("ix_class_reminder_campaigns_class_created", table_name="class_reminder_campaigns")
    op.drop_table("class_reminder_campaigns")
    op.drop_index("ix_class_reminder_settings_next_send_at", table_name="class_reminder_settings")
    op.drop_column("class_reminder_settings", "message_template")
    op.drop_index("ix_class_reminder_settings_class_id", table_name="class_reminder_settings")
    op.drop_table("class_reminder_settings")
    op.drop_index("ix_class_reminder_events_class_id", table_name="class_reminder_events")
    op.drop_index("ix_class_reminder_events_class_date_active", table_name="class_reminder_events")
    op.drop_table("class_reminder_events")
