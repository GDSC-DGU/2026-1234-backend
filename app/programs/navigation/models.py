from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.time import utc_now
from app.core.database import Base


class SavedRoute(Base):
    """사용자가 저장한 경로. 출발·도착·옵션만 저장하고, 경로 자체는 열 때마다 다시 계산한다.

    share_token이 있으면 그 토큰을 아는 사람은 로그인 없이 볼 수 있다. 공유를 끄면 비운다.
    """

    __tablename__ = "saved_routes"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "from_place_id",
            "to_place_id",
            "mode",
            "avoid_road",
            "avoid_stairs",
            name="uq_saved_routes_user_route",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(100))
    from_place_id: Mapped[int]
    from_name: Mapped[str] = mapped_column(String(100))
    to_place_id: Mapped[int]
    to_name: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(10))  # FASTEST, EASIEST
    avoid_road: Mapped[bool]
    avoid_stairs: Mapped[bool]
    total_seconds: Mapped[int]  # 저장할 때 계산한 시간 (목록에 보여 준다)
    share_token: Mapped[str | None] = mapped_column(String(32), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
