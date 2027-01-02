"""AI 서비스 연결부.

`AI_SERVICE_URL`이 있으면 AI 서비스의 `POST /agent/respond`를 부르고(`HttpAiClient`),
연결할 AI가 없으면 임시 답변(`FakeAiClient`)을 쓴다. 형식은 위키 AI_연동_명세서 2장이다.
어느 것을 쓸지는 `dependencies.py`가 고른다.
"""

import asyncio
from typing import Any

import httpx
from pydantic import Field

from app.chat.ai_types import RESPONSE_BUDGET_SECONDS, AiReply, AiWorkedThenFailed, ChatTurn
from app.common.schemas import CamelModel
from app.programs.schemas import UserLocation

# 연결조차 안 되면 일찍 포기한다.
# 전체 시간이 다 되기 전에 끝나야 "AI가 일하지 않은 실패"로 알 수 있다.
CONNECT_TIMEOUT_SECONDS = 5.0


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
        # httpx의 timeout은 데이터를 받는 간격이라 전체 시간은 따로 잰다
        self._total_timeout = min(timeout_seconds, RESPONSE_BUDGET_SECONDS)
        self._timeout = httpx.Timeout(
            timeout_seconds, connect=min(timeout_seconds, CONNECT_TIMEOUT_SECONDS)
        )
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
            try:
                async with asyncio.timeout(self._total_timeout):
                    response = await client.post(self._url, json=payload, headers=self._headers)
            except (
                httpx.ReadTimeout,
                TimeoutError,
            ) as exc:  # 요청은 전달됐다. AI는 답을 만들고 있었다
                raise AiWorkedThenFailed from exc
            response.raise_for_status()
        try:
            body = AgentRespondResponse.model_validate(response.json())
        except ValueError as exc:  # 200을 받았으니 읽지 못해도 비용은 들었다
            # 검증 오류 문구에는 답변 내용이 들어 있어 로그에 남지 않게 잇지 않는다 (from None)
            raise AiWorkedThenFailed(f"읽을 수 없는 응답입니다 ({type(exc).__name__})") from None
        return AiReply(reply=body.reply, result_ids=body.result_ids)
