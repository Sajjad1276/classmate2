"""Add Telegram-backed video teaching courses and student progress."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_video_teaching"
down_revision: Union[str, None] = "0011_reminder_message_template"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "video_courses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("title", sa.String(length=180), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "subject_id",
            sa.Integer(),
            sa.ForeignKey("subjects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("grade", sa.String(length=32), nullable=True),
        sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_video_courses_published_active", "video_courses", ["is_published", "is_active"])

    op.create_table(
        "video_course_classes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "course_id",
            sa.Integer(),
            sa.ForeignKey("video_courses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "class_id",
            sa.Integer(),
            sa.ForeignKey("classes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("course_id", "class_id", name="uq_video_course_class"),
    )
    op.create_index("ix_video_course_classes_course_id", "video_course_classes", ["course_id"])
    op.create_index("ix_video_course_classes_class_id", "video_course_classes", ["class_id"])

    op.create_table(
        "video_sessions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "course_id",
            sa.Integer(),
            sa.ForeignKey("video_courses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=180), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("storage_chat_id", sa.BigInteger(), nullable=False),
        sa.Column("storage_message_id", sa.Integer(), nullable=False),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("course_id", "sequence", name="uq_video_session_course_sequence"),
        sa.UniqueConstraint(
            "storage_chat_id",
            "storage_message_id",
            name="uq_video_session_storage_message",
        ),
        sa.CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds > 0",
            name="ck_video_session_duration_positive",
        ),
    )
    op.create_index("ix_video_sessions_course_id", "video_sessions", ["course_id"])
    op.create_index(
        "ix_video_sessions_course_published_sequence",
        "video_sessions",
        ["course_id", "is_published", "sequence"],
    )

    op.create_table(
        "video_progress",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            sa.Integer(),
            sa.ForeignKey("video_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "session_id", name="uq_video_progress_user_session"),
    )
    op.create_index("ix_video_progress_user_id", "video_progress", ["user_id"])
    op.create_index("ix_video_progress_session_id", "video_progress", ["session_id"])
    op.create_index(
        "ix_video_progress_user_completed",
        "video_progress",
        ["user_id", "completed_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_video_progress_user_completed", table_name="video_progress")
    op.drop_index("ix_video_progress_session_id", table_name="video_progress")
    op.drop_index("ix_video_progress_user_id", table_name="video_progress")
    op.drop_table("video_progress")
    op.drop_index("ix_video_sessions_course_published_sequence", table_name="video_sessions")
    op.drop_index("ix_video_sessions_course_id", table_name="video_sessions")
    op.drop_table("video_sessions")
    op.drop_index("ix_video_course_classes_class_id", table_name="video_course_classes")
    op.drop_index("ix_video_course_classes_course_id", table_name="video_course_classes")
    op.drop_table("video_course_classes")
    op.drop_index("ix_video_courses_published_active", table_name="video_courses")
    op.drop_table("video_courses")
