from datetime import datetime
from typing import Annotated

from pydantic import Field, field_validator

from app.common.schemas import CamelModel


class UserResponse(CamelModel):
    id: int
    email: str
    name: str | None
    picture_url: str | None
    is_admin: bool
    created_at: datetime


# 프론트가 정한 캐릭터·위젯 이름. 예: akonyang, cafeteria
SettingName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,30}$")]


class UserSettingsResponse(CamelModel):
    """화면 설정. 고르지 않은 값은 null이고, 프론트의 기본값을 쓰면 된다."""

    character: str | None = None
    home_widgets: list[str] | None = None


class UpdateUserSettingsRequest(CamelModel):
    """보낸 필드만 바꾼다. null을 보내면 기본값으로 돌아간다."""

    character: SettingName | None = Field(None, description="캐릭터 이름. 예: akonyang")
    home_widgets: list[SettingName] | None = Field(
        None,
        max_length=20,
        description='홈 화면 위젯 이름을 보이는 순서대로. 예: ["search", "timetable", "cafeteria"]',
    )

    @field_validator("home_widgets")
    @classmethod
    def reject_duplicates(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("같은 위젯을 두 번 넣을 수 없습니다.")
        return value
