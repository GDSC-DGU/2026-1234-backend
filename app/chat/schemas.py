from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from app.common.schemas import CamelModel
from app.programs.schemas import UserLocation

MessageRole = Literal["user", "assistant"]


class Card(CamelModel):
    """답변과 함께 화면에 보여 줄 skill 결과. 예: 길안내 지도."""

    tool_name: str
    ui: dict[str, Any]


class MessageResponse(CamelModel):
    id: int
    role: MessageRole
    content: str
    cards: list[Card]
    created_at: datetime


class ConversationSummary(CamelModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationDetail(ConversationSummary):
    messages: list[MessageResponse]


class CreateConversationRequest(CamelModel):
    title: str | None = Field(default=None, max_length=100)


class SendMessageRequest(CamelModel):
    content: str = Field(min_length=1, max_length=2000)
    location: UserLocation | None = Field(
        None, description="현재 위치(GPS). 길안내 출발지를 정할 때만 쓰고 저장하지 않는다"
    )

    @field_validator("content")
    @classmethod
    def reject_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("메시지를 입력해 주세요.")
        return value


class SendMessageResponse(CamelModel):
    user_message: MessageResponse
    assistant_message: MessageResponse
    remaining_today: int
