"""채팅 요청에 필요한 의존성. 어떤 AI로 답할지 여기서 고른다."""

from typing import Annotated

from fastapi import Depends

from app.auth.dependencies import CurrentUser, SessionDep, SettingsDep
from app.chat.agent import AgentAiClient
from app.chat.ai_client import FakeAiClient, HttpAiClient
from app.chat.ai_types import AiClient
from app.chat.llm_openai import OpenAiCompatibleLlm
from app.programs.dependencies import get_registry, get_result_store
from app.programs.registry import ToolRegistry
from app.programs.result_store import ResultStore
from app.programs.schemas import ToolContext


def get_tool_context(user: CurrentUser, session: SessionDep) -> ToolContext:
    """채팅에서 부르는 tool에 넘길 문맥 (질문한 사용자, 요청의 DB 세션)."""
    return ToolContext(user=user, session=session)


def get_ai_client(
    settings: SettingsDep,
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
        llm = OpenAiCompatibleLlm(
            settings.llm_base_url.strip(),
            settings.llm_api_key.strip(),
            settings.llm_model.strip(),
            settings.ai_timeout_seconds,
            chat_path=settings.llm_chat_path,
        )
        return AgentAiClient(llm, registry, store, settings.tool_timeout_seconds, context=context)
    return FakeAiClient()
