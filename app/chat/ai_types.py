"""채팅이 AI와 주고받는 형식. 어떤 AI를 쓰는지와 상관없이 같다."""

from dataclasses import dataclass, field
from typing import Protocol

from app.chat.schemas import MessageRole
from app.programs.schemas import UserLocation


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
