from typing import Literal

from pydantic import BaseModel, Field

from app.common.schemas import CamelModel

GuideTopic = Literal["ALL", "CHAT", "NAVIGATION", "TIMETABLE", "LOCATION", "ACCOUNT"]

TOPIC_DESCRIPTION = (
    "ALL=처음 쓰는 사람용 전체 안내, CHAT=채팅으로 물을 수 있는 것, "
    "NAVIGATION=캠퍼스 길안내, TIMETABLE=내 시간표, LOCATION=현재 위치(GPS), "
    "ACCOUNT=로그인·대화 저장·탈퇴"
)


class GetUsageInput(BaseModel):
    topic: GuideTopic = Field("ALL", description=TOPIC_DESCRIPTION)


class GuideSection(CamelModel):
    title: str
    items: list[str]


class GuideResponse(CamelModel):
    topic: GuideTopic
    title: str
    sections: list[GuideSection]
    examples: list[str] = Field(description="바로 해 볼 질문 예시. 추천 질문 버튼으로 써도 된다")
    markdown: str = Field(description="채팅 말풍선에 그대로 넣을 수 있는 안내 글 (마크다운)")
