"""AI 답변을 기다리는 동안 DB 연결을 붙잡지 않는지 확인한다.

트랜잭션이 열려 있으면 그동안 DB 연결 하나를 계속 쓴다. AI 답변은 수십 초 걸릴 수 있어서,
동시 채팅이 많으면 연결이 모자라 다른 요청까지 멈춘다.
"""

from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat import dependencies
from app.chat.agent import LlmStep, ToolCall, ToolSpec, TranscriptItem
from app.core.config import Settings
from app.core.database import get_session
from app.main import app
from tests.conftest import auth

pytestmark = pytest.mark.anyio

ALICE = auth("alice@dgu.ac.kr")


@pytest.fixture
def sessions(client: AsyncClient) -> list[AsyncSession]:
    """요청마다 만들어진 DB 세션을 모아 둔다."""
    seen: list[AsyncSession] = []
    original = app.dependency_overrides[get_session]

    async def recording_session() -> AsyncIterator[AsyncSession]:
        async for session in original():
            seen.append(session)
            yield session

    app.dependency_overrides[get_session] = recording_session
    return seen


class WatchingLlm:
    """LLM을 부르는 순간마다 DB 트랜잭션이 열려 있는지 기록한다."""

    def __init__(self, sessions: list[AsyncSession]) -> None:
        self._sessions = sessions
        self._steps = [
            # ui가 없어 결과를 DB에 저장하지 않는 tool (저장하면서 커밋되는 일이 없다)
            LlmStep(text="", tool_calls=[ToolCall("c1", "timetable_get_courses", {})]),
            LlmStep(text="등록된 수업이 없어요."),
        ]
        self.open_transactions: list[bool] = []

    async def next_step(
        self, system: str, transcript: list[TranscriptItem], tools: list[ToolSpec]
    ) -> LlmStep:
        self.open_transactions.append(any(s.in_transaction() for s in self._sessions))
        return self._steps.pop(0)


async def test_no_transaction_is_open_while_waiting_for_llm(
    client: AsyncClient,
    settings: Settings,
    sessions: list[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.llm_base_url, settings.llm_model, settings.llm_api_key = "https://gw.test", "m", "k"
    llm = WatchingLlm(sessions)
    monkeypatch.setattr(dependencies, "OpenAiCompatibleLlm", lambda *args, **kwargs: llm)
    created = await client.post("/api/v1/conversations", json={}, headers=ALICE)

    response = await client.post(
        f"/api/v1/conversations/{created.json()['id']}/messages",
        json={"content": "내 시간표 보여줘"},
        headers=ALICE,
    )

    assert response.status_code == 201, response.text
    assert response.json()["assistantMessage"]["content"] == "등록된 수업이 없어요."
    assert llm.open_transactions == [False, False]  # 첫 질문, tool 실행 뒤
