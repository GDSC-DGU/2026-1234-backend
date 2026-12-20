"""add user_id to tool_results

Revision ID: 8fc2ef151e11
Revises: cda2c8c3cdd3
Create Date: 2026-12-20 22:34:31.428386

tool 결과(카드 데이터)에 만든 사용자를 기록한다. 그 사용자의 채팅에만 카드로 붙이고,
회원 탈퇴 때 함께 지운다. AI 서비스가 /api/v1/skills로 만든 결과는 사용자를 몰라 NULL이다.

SQLite는 ALTER로 외래키를 추가하지 못해서 batch_alter_table을 쓴다 (PostgreSQL에서는 일반 ALTER).
외래키에 이름을 붙여야 downgrade에서 지울 수 있다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8fc2ef151e11"
down_revision: str | Sequence[str] | None = "cda2c8c3cdd3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK_NAME = "fk_tool_results_user_id_users"


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("tool_results") as batch_op:
        batch_op.add_column(sa.Column("user_id", sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f("ix_tool_results_user_id"), ["user_id"], unique=False)
        batch_op.create_foreign_key(FK_NAME, "users", ["user_id"], ["id"], ondelete="CASCADE")


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("tool_results") as batch_op:
        batch_op.drop_constraint(FK_NAME, type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_tool_results_user_id"))
        batch_op.drop_column("user_id")
