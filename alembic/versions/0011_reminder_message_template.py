"""Add the owner-editable reminder message template.

Revision ID: 0011_reminder_message_template
Revises: 0010_owner_managed_reminders
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_reminder_message_template"
down_revision: Union[str, None] = "0010_owner_managed_reminders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULT_TEMPLATE = (
    "⌯ یادآوری برنامهٔ {class_name}\n\n"
    "◈ برنامهٔ پیش‌رو\n\n"
    "{events}\n\n"
    "ᯓ ClassMate"
)


def upgrade() -> None:
    op.add_column(
        "class_reminder_settings",
        sa.Column(
            "message_template",
            sa.Text(),
            nullable=False,
            server_default=DEFAULT_TEMPLATE,
        ),
    )
    op.alter_column(
        "class_reminder_settings",
        "message_template",
        server_default=None,
    )


def downgrade() -> None:
    op.drop_column("class_reminder_settings", "message_template")
