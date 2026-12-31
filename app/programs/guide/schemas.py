from typing import Literal

from pydantic import BaseModel, Field

GuideTopic = Literal["ALL", "CHAT", "NAVIGATION", "TIMETABLE", "LOCATION", "ACCOUNT"]


class GetUsageInput(BaseModel):
    topic: GuideTopic = Field(
        "ALL",
        description=(
            "ALL=처음 쓰는 사람용 전체 안내, CHAT=채팅으로 물을 수 있는 것, "
            "NAVIGATION=캠퍼스 길안내, TIMETABLE=내 시간표, LOCATION=현재 위치(GPS), "
            "ACCOUNT=로그인·대화 저장·탈퇴"
        ),
    )
