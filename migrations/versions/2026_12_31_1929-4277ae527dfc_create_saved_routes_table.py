"""create saved_routes table

Revision ID: 4277ae527dfc
Revises: eb6fbebf5634
Create Date: 2026-12-31 19:29:05.596529

사용자가 저장한 경로와 공유 토큰을 저장한다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4277ae527dfc"
down_revision: str | Sequence[str] | None = "eb6fbebf5634"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "saved_routes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("from_place_id", sa.Integer(), nullable=False),
        sa.Column("from_name", sa.String(length=100), nullable=False),
        sa.Column("to_place_id", sa.Integer(), nullable=False),
        sa.Column("to_name", sa.String(length=100), nullable=False),
        sa.Column("mode", sa.String(length=10), nullable=False),
        sa.Column("avoid_road", sa.Boolean(), nullable=False),
        sa.Column("avoid_stairs", sa.Boolean(), nullable=False),
        sa.Column("total_seconds", sa.Integer(), nullable=False),
        sa.Column("share_token", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("share_token"),
        sa.UniqueConstraint(
            "user_id",
            "from_place_id",
            "to_place_id",
            "mode",
            "avoid_road",
            "avoid_stairs",
            name="uq_saved_routes_user_route",
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("saved_routes")
