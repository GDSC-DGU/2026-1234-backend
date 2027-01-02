"""채팅이 AI와 주고받는 형식. 어떤 AI를 쓰는지와 상관없이 같다."""

from dataclasses import dataclass, field
from typing import Protocol

from app.chat.schemas import MessageRole
from app.programs.schemas import UserLocation

# 답변 하나를 만드는 데 쓸 수 있는 전체 시간. 운영은 Firebase Hosting을 거치는데, 60초가 지나면
# 프론트가 504를 받는다. 로그인 확인과 DB 저장에 쓸 시간을 남겨 그보다 짧게 둔다.
RESPONSE_BUDGET_SECONDS = 50.0


@dataclass(frozen=True)
class ChatTurn:
    role: MessageRole
    content: str


@dataclass(frozen=True)
class AiReply:
    reply: str
    # skill 결과 ID. 백엔드가 이 ID로 화면용 데이터(ui)를 찾아 메시지에 붙인다.
    result_ids: list[str] = field(default_factory=list)


class AiWorkedThenFailed(Exception):
    """AI가 이미 일을 한 뒤에 실패했다. 하루 횟수를 돌려주지 않는다."""


class AiClient(Protocol):
    async def respond(
        self,
        conversation_id: int,
        messages: list[ChatTurn],
        *,
        location: UserLocation | None = None,
    ) -> AiReply: ...
