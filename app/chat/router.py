from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.auth.dependencies import CurrentUser, SessionDep, SettingsDep
from app.chat import service
from app.chat.ai_types import AiClient
from app.chat.dependencies import get_ai_client
from app.chat.schemas import (
    ConversationDetail,
    ConversationSummary,
    CreateConversationRequest,
    SendMessageRequest,
    SendMessageResponse,
)
from app.common.ids import DbId
from app.common.schemas import ItemsResponse
from app.programs.dependencies import get_result_store
from app.programs.result_store import ResultStore

router = APIRouter(prefix="/api/v1/conversations", tags=["chat"])

MAX_DB_INT = 2**31 - 1  # PostgreSQL INTEGER 최댓값. 넘으면 DB 오류가 난다
Limit = Annotated[int | None, Query(ge=1, le=100, description="최대 개수. 없으면 전체")]


@router.post(
    "",
    response_model=ConversationSummary,
    status_code=status.HTTP_201_CREATED,
    summary="새 대화 만들기",
)
async def create_conversation(
    body: CreateConversationRequest, user: CurrentUser, session: SessionDep
) -> ConversationSummary:
    return await service.create_conversation(session, user, body.title)


@router.get(
    "",
    response_model=ItemsResponse[ConversationSummary],
    status_code=status.HTTP_200_OK,
    summary="내 대화 목록 (최근 대화부터)",
)
async def list_conversations(
    user: CurrentUser,
    session: SessionDep,
    limit: Limit = None,
    offset: Annotated[int, Query(ge=0, le=MAX_DB_INT, description="건너뛸 개수")] = 0,
) -> ItemsResponse[ConversationSummary]:
    items = await service.list_conversations(session, user, limit=limit, offset=offset)
    return ItemsResponse(items=items)


@router.get(
    "/{conversation_id}",
    response_model=ConversationDetail,
    status_code=status.HTTP_200_OK,
    summary="대화 하나와 메시지",
    description=(
        "메시지는 오래된 것부터 준다. limit을 주면 가장 최근 메시지부터 그만큼만 준다. "
        "더 앞의 메시지는 받은 것 중 첫 메시지의 id를 beforeId로 보내서 받는다."
    ),
)
async def read_conversation(
    conversation_id: DbId,
    user: CurrentUser,
    session: SessionDep,
    limit: Limit = None,
    before_id: Annotated[
        int | None,
        Query(alias="beforeId", ge=1, le=MAX_DB_INT, description="이 메시지보다 앞의 것만"),
    ] = None,
) -> ConversationDetail:
    return await service.get_conversation(
        session, conversation_id, user, limit=limit, before_id=before_id
    )


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    summary="대화 삭제",
)
async def delete_conversation(
    conversation_id: DbId, user: CurrentUser, session: SessionDep
) -> None:
    await service.delete_conversation(session, conversation_id, user)


@router.post(
    "/{conversation_id}/messages",
    response_model=SendMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="메시지 보내기 → AI 답변 (하루 보낼 수 있는 수 제한)",
)
async def send_message(
    conversation_id: DbId,
    body: SendMessageRequest,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
    ai: Annotated[AiClient, Depends(get_ai_client)],
    store: Annotated[ResultStore, Depends(get_result_store)],
) -> SendMessageResponse:
    return await service.send_message(
        session, conversation_id, user, body.content, ai, store, settings, location=body.location
    )
