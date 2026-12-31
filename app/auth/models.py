from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    firebase_uid: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    name: Mapped[str | None] = mapped_column(String(100))
    picture_url: Mapped[str | None] = mapped_column(String(2048))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserSettings(Base):
    """사용자가 고른 화면 설정. 한 번도 바꾸지 않은 사용자는 행이 없다.

    캐릭터와 위젯의 종류는 프론트가 정한다. 백엔드는 이름만 저장한다.
    """

    __tablename__ = "user_settings"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    character: Mapped[str | None] = mapped_column(String(30))
    # 홈 화면 위젯 이름 (보이는 순서). None은 기본 화면, []는 위젯을 모두 뺀 화면
    home_widgets: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
