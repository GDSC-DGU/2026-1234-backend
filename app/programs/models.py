from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utc_now() -> datetime:
    return datetime.now(UTC)


class StoredToolResult(Base):
    """tool 결과의 화면용 데이터(ui). 채팅 창구가 resultId로 꺼내 카드로 붙인다.

    Cloud Run 인스턴스가 여러 대여도 같은 데이터를 보도록 DB에 둔다. 보관 시간이 지나면 지운다.
    user_id는 결과를 만든 사용자다 (채팅에서 부른 tool). 그 사용자의 채팅에만 카드로 붙는다.
    AI 서비스가 /api/v1/skills로 부른 결과는 사용자를 몰라 비어 있다 (학식·공지 같은 공용 정보).
    """

    __tablename__ = "tool_results"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # r_<uuid hex>
    tool_name: Mapped[str] = mapped_column(String(64))
    ui: Mapped[dict[str, Any]] = mapped_column(JSON)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
