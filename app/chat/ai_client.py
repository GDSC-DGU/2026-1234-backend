"""AI 서비스 연결부.

`AI_SERVICE_URL`이 있으면 AI 서비스의 `POST /agent/respond`를 부르고(`HttpAiClient`),
비어 있으면 임시 답변(`FakeAiClient`)을 쓴다. 형식은 위키 AI_연동_명세서 2장이다.
"""

from dataclasses import dataclass, field
from typing import Annotated, Any, Protocol

import httpx
from fastapi import Depends
from pydantic import Field

from app.auth.dependencies import CurrentUser, SessionDep
from app.chat.schemas import MessageRole
from app.common.schemas import CamelModel
from app.core.config import Settings, get_settings
from app.programs.dependencies import get_registry, get_result_store
from app.programs.registry import ToolRegistry
from app.programs.result_store import ResultStore
from app.programs.schemas import ToolContext, UserLocation


@dataclass(frozen=True)
class ChatTurn:
    role: MessageRole
    content: str


@dataclass(frozen=True)
class AiReply:
    reply: str
    # skill 결과 ID. 백엔드가 이 ID로 화면용 데이터(ui)를 찾아 메시지에 붙인다.
    result_ids: list[str] = field(default_factory=list)


class AiClient(Protocol):
    async def respond(
        self,
        conversation_id: int,
        messages: list[ChatTurn],
        *,
        location: UserLocation | None = None,
    ) -> AiReply: ...


class FakeAiClient:
    """AI 서비스 연결 전 임시 응답. 받은 메시지를 그대로 돌려준다."""

    async def respond(
        self,
        conversation_id: int,
        messages: list[ChatTurn],
        *,
        location: UserLocation | None = None,
    ) -> AiReply:
        last = messages[-1].content if messages else ""
        return AiReply(reply=f"(AI 연결 전 임시 답변) 받은 메시지: {last}")


class AgentRespondResponse(CamelModel):
    """AI 서비스 응답. 형식이 다르면 검증 오류 → 채팅은 502 AI_UNAVAILABLE."""

    reply: str
    result_ids: list[str] = Field(default_factory=list)


class HttpAiClient:
    """AI 서비스의 POST /agent/respond를 부른다. 실패하면 예외를 던진다 (채팅이 502로 바꾼다)."""

    def __init__(
        self,
        base_url: str,
        service_key: str,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,  # 테스트용
    ) -> None:
        self._url = base_url.rstrip("/") + "/agent/respond"
        self._headers = {"X-Service-Key": service_key} if service_key else {}
        self._timeout = timeout_seconds
        self._transport = transport

    async def respond(
        self,
        conversation_id: int,
        messages: list[ChatTurn],
        *,
        location: UserLocation | None = None,
    ) -> AiReply:
        payload: dict[str, Any] = {
            "conversationId": conversation_id,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        if location is not None:
            payload["location"] = location.model_dump(mode="json", by_alias=True)
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            response = await client.post(self._url, json=payload, headers=self._headers)
            response.raise_for_status()
        body = AgentRespondResponse.model_validate(response.json())
        return AiReply(reply=body.reply, result_ids=body.result_ids)


def get_tool_context(user: CurrentUser, session: SessionDep) -> ToolContext:
    """채팅에서 부르는 tool에 넘길 문맥 (질문한 사용자, 요청의 DB 세션)."""
    return ToolContext(user=user, session=session)


def get_ai_client(
    settings: Annotated[Settings, Depends(get_settings)],
    store: Annotated[ResultStore, Depends(get_result_store)],
    registry: Annotated[ToolRegistry, Depends(get_registry)],
    context: Annotated[ToolContext, Depends(get_tool_context)],
) -> AiClient:
    """어떤 AI로 답할지 고른다.

    1. `AI_SERVICE_URL`이 있으면 별도 AI 서비스 (`HttpAiClient`)
    2. `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`가 모두 있으면 백엔드 안 에이전트 (`AgentAiClient`)
    3. 둘 다 없으면 임시 답변 (`FakeAiClient`)
    """
    if settings.ai_service_url.strip():
        return HttpAiClient(
            settings.ai_service_url.strip(), settings.ai_service_key, settings.ai_timeout_seconds
        )
    if settings.llm_enabled:
        # agent.py가 이 모듈(ChatTurn, AiReply)을 import하므로 여기서 늦게 불러온다
        from app.chat.agent import AgentAiClient
        from app.chat.llm_openai import OpenAiCompatibleLlm

        llm = OpenAiCompatibleLlm(
            settings.llm_base_url.strip(),
            settings.llm_api_key.strip(),
            settings.llm_model.strip(),
            settings.ai_timeout_seconds,
            chat_path=settings.llm_chat_path,
        )
        return AgentAiClient(llm, registry, store, settings.tool_timeout_seconds, context=context)
    return FakeAiClient()
