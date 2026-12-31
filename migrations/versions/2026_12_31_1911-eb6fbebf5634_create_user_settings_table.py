"""create user_settings table

Revision ID: eb6fbebf5634
Revises: 8fc2ef151e11
Create Date: 2026-12-31 19:11:43.542721

사용자가 고른 캐릭터와 홈 화면 구성을 저장한다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "eb6fbebf5634"
down_revision: str | Sequence[str] | None = "8fc2ef151e11"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "user_settings",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("character", sa.String(length=30), nullable=True),
        sa.Column("home_widgets", sa.JSON(none_as_null=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("user_settings")
