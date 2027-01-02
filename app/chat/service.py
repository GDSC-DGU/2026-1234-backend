import logging
from datetime import date, timedelta

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.chat import repository
from app.chat.ai_types import AiClient, AiWorkedThenFailed, ChatTurn
from app.chat.models import Conversation, Message
from app.chat.schemas import (
    Card,
    ConversationDetail,
    ConversationSummary,
    MessageResponse,
    SendMessageResponse,
)
from app.common.exceptions import AppException, NotFoundException
from app.common.time import today_kst, utc_now
from app.core.config import Settings
from app.programs import service as programs_service
from app.programs.result_store import ResultStore
from app.programs.schemas import UserLocation

logger = logging.getLogger(__name__)

DEFAULT_TITLE = "새 대화"
TITLE_FROM_MESSAGE_LENGTH = 30
MAX_CARDS = 10  # 답변 하나에 붙일 카드 최대 개수 (에이전트의 tool 실행 한도와 같다)


def to_message_response(message: Message) -> MessageResponse:
    return MessageResponse(
        id=message.id,
        role=message.role,  # type: ignore[arg-type]
        content=message.content,
        cards=[Card.model_validate(card) for card in message.cards or []],
        created_at=message.created_at,
    )


def to_summary(conversation: Conversation) -> ConversationSummary:
    return ConversationSummary(
        id=conversation.id,
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


def _conversation_not_found() -> NotFoundException:
    return NotFoundException("CONVERSATION_NOT_FOUND", "대화를 찾을 수 없습니다.")


async def _get_owned(session: AsyncSession, conversation_id: int, user: User) -> Conversation:
    conversation = await repository.get_conversation(session, conversation_id, user.id)
    if conversation is None:
        raise _conversation_not_found()
    return conversation


async def create_conversation(
    session: AsyncSession, user: User, title: str | None
) -> ConversationSummary:
    conversation = await repository.create_conversation(
        session, user.id, (title or "").strip() or DEFAULT_TITLE
    )
    return to_summary(conversation)


async def list_conversations(
    session: AsyncSession, user: User, *, limit: int | None = None, offset: int = 0
) -> list[ConversationSummary]:
    conversations = await repository.list_conversations(
        session, user.id, limit=limit, offset=offset
    )
    return [to_summary(c) for c in conversations]


async def get_conversation(
    session: AsyncSession,
    conversation_id: int,
    user: User,
    *,
    limit: int | None = None,
    before_id: int | None = None,
) -> ConversationDetail:
    conversation = await _get_owned(session, conversation_id, user)
    messages = await repository.recent_messages(
        session, conversation_id, limit, before_id=before_id
    )
    return ConversationDetail(
        **to_summary(conversation).model_dump(),
        messages=[to_message_response(m) for m in messages],
    )


async def delete_conversation(session: AsyncSession, conversation_id: int, user: User) -> None:
    conversation = await _get_owned(session, conversation_id, user)
    await repository.delete_conversation(session, conversation)


async def _collect_cards(store: ResultStore, result_ids: list[str], owner_id: int) -> list[dict]:
    cards = []
    for result_id in list(dict.fromkeys(result_ids))[:MAX_CARDS]:  # 순서를 지키며 중복 제거
        stored = await programs_service.get_ui_result(store, result_id, owner_id)
        if stored is None:
            logger.warning("skill 결과를 찾지 못했습니다 (만료 또는 다른 사용자): %s", result_id)
            continue
        cards.append(Card(tool_name=stored.tool_name, ui=stored.ui).model_dump(by_alias=True))
    return cards


async def _give_back_usage(session: AsyncSession, user_id: int, day: date) -> None:
    """예약한 횟수를 되돌린다. 되돌리지 못해도 예외를 내지 않는다 (원래 오류인 502를 가린다)."""
    try:
        # tool이 같은 세션에서 저장에 실패했으면 rollback하기 전에는 세션을 쓸 수 없다
        await session.rollback()
        await repository.release_daily_message(session, user_id, day)
    except Exception:
        logger.exception("하루 사용량을 되돌리지 못했습니다 (user=%s)", user_id)


async def send_message(
    session: AsyncSession,
    conversation_id: int,
    user: User,
    content: str,
    ai: AiClient,
    store: ResultStore,
    settings: Settings,
    location: UserLocation | None = None,
) -> SendMessageResponse:
    """메시지를 AI에 보내고 답변과 함께 저장한다. location은 AI에 넘기기만 하고 저장하지 않는다."""
    conversation = await _get_owned(session, conversation_id, user)
    # rollback하면 ORM 객체를 다시 읽어야 해서, AI를 부른 뒤에 쓸 값은 미리 꺼내 둔다.
    user_id = user.id
    has_default_title = conversation.title == DEFAULT_TITLE

    # AI를 부르기 전에 오늘 사용량을 먼저 1 예약한다 (동시 요청도 한도를 넘지 못함).
    day = today_kst()
    used = await repository.reserve_daily_message(
        session, user_id, day, settings.daily_message_limit
    )
    if used is None:
        raise AppException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "DAILY_LIMIT_EXCEEDED",
            f"오늘 보낼 수 있는 메시지({settings.daily_message_limit}개)를 모두 썼습니다.",
        )

    history = await repository.recent_messages(
        session, conversation_id, settings.chat_history_limit - 1
    )
    turns = [ChatTurn(role=m.role, content=m.content) for m in history]  # type: ignore[arg-type]
    turns.append(ChatTurn(role="user", content=content))
    # 조회가 연 트랜잭션을 끝낸다. AI 답변을 기다리는 수십 초 동안 DB 연결을 붙잡지 않기 위해서다.
    await session.commit()

    try:
        reply = await ai.respond(conversation_id, turns, location=location)
    except Exception as exc:
        # 실패한 질문은 세지 않는다. 다만 AI가 이미 일을 했다면 비용이 들었으므로 센다
        # (돌려주면 오래 걸리는 질문을 한도 없이 보낼 수 있다).
        if not isinstance(exc, (AiWorkedThenFailed, TimeoutError)):
            await _give_back_usage(session, user_id, day)
        logger.exception("AI 서비스 호출 실패 (conversation=%s)", conversation_id)
        raise AppException(
            status.HTTP_502_BAD_GATEWAY,
            "AI_UNAVAILABLE",
            "AI 서비스가 응답하지 않습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc

    now = utc_now()
    user_message = Message(
        conversation_id=conversation_id,
        user_id=user_id,
        role="user",
        content=content,
        cards=[],
        created_at=now,
    )
    assistant_message = Message(
        conversation_id=conversation_id,
        user_id=user_id,
        role="assistant",
        content=reply.reply,
        cards=await _collect_cards(store, reply.result_ids, user_id),
        created_at=now + timedelta(microseconds=1),
    )
    is_first = has_default_title and not history
    saved = await repository.add_messages(
        session,
        conversation_id,
        [user_message, assistant_message],
        updated_at=now,
        title=content.strip()[:TITLE_FROM_MESSAGE_LENGTH] if is_first else None,
    )
    if not saved:
        # 답변을 기다리는 동안 대화를 지웠거나 탈퇴했다.
        # AI는 이미 일했으므로 횟수는 돌려주지 않는다.
        raise _conversation_not_found()

    return SendMessageResponse(
        user_message=to_message_response(user_message),
        assistant_message=to_message_response(assistant_message),
        remaining_today=max(0, settings.daily_message_limit - used),
    )


def start_daily_usage(session: AsyncSession, user_id: int, day: date, count: int) -> None:
    """다시 가입한 사용자의 오늘 사용량을 탈퇴 전 횟수에서 시작한다 (커밋은 부른 쪽이 한다)."""
    repository.start_daily_usage(session, user_id, day, count)


async def delete_user_data(session: AsyncSession, user_id: int, day: date) -> int:
    """회원 탈퇴: 대화 기록과 하루 사용량을 지우고 day에 쓴 횟수를 돌려준다.

    커밋은 부른 쪽이 한다.
    """
    return await repository.delete_user_data(session, user_id, day)
