from collections.abc import Sequence
from datetime import date, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat.models import Conversation, DailyUsage, Message


async def create_conversation(session: AsyncSession, user_id: int, title: str) -> Conversation:
    conversation = Conversation(user_id=user_id, title=title)
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return conversation


async def list_conversations(
    session: AsyncSession, user_id: int, *, limit: int | None = None, offset: int = 0
) -> Sequence[Conversation]:
    """최근 대화부터 offset개를 건너뛰고 limit개. limit이 없으면 나머지 전부."""
    result = await session.execute(
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return result.scalars().all()


async def get_conversation(
    session: AsyncSession, conversation_id: int, user_id: int
) -> Conversation | None:
    """남의 대화는 없는 것으로 본다 (user_id까지 맞아야 찾는다)."""
    result = await session.execute(
        select(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
    )
    return result.scalar_one_or_none()


async def delete_conversation(session: AsyncSession, conversation: Conversation) -> None:
    # PostgreSQL은 FK의 ON DELETE CASCADE로 지워지지만, 로컬 SQLite는 FK 검사가 꺼져 있어서
    # 메시지를 직접 먼저 지운다.
    await session.execute(delete(Message).where(Message.conversation_id == conversation.id))
    await session.delete(conversation)
    await session.commit()


async def recent_messages(
    session: AsyncSession,
    conversation_id: int,
    limit: int | None = None,
    *,
    before_id: int | None = None,
) -> list[Message]:
    """최근 메시지 limit개를 오래된 것부터 돌려준다. limit이 없으면 전부.

    before_id를 주면 그 메시지보다 앞의 것만 본다.
    """
    query = select(Message).where(Message.conversation_id == conversation_id)
    if before_id is not None:
        query = query.where(Message.id < before_id)
    result = await session.execute(query.order_by(Message.id.desc()).limit(limit))
    return list(reversed(result.scalars().all()))


def _upsert(session: AsyncSession):  # noqa: ANN202  dialect별 insert 함수
    """ON CONFLICT를 쓰는 insert. 운영은 PostgreSQL, 테스트·로컬은 SQLite다."""
    if session.get_bind().dialect.name == "postgresql":
        return postgresql_insert
    return sqlite_insert


async def reserve_daily_message(
    session: AsyncSession, user_id: int, day: date, limit: int
) -> int | None:
    """오늘 사용량을 1 올리고 올린 뒤의 값을 돌려준다. 이미 한도면 올리지 않고 None.

    "없으면 1로 넣고, 있으면 한도 미만일 때만 +1"을 SQL 한 번으로 해서,
    동시에 들어온 요청이 같은 남은 한도를 함께 쓰지 못하게 한다.
    """
    if limit <= 0:
        return None
    insert = _upsert(session)
    stmt = (
        insert(DailyUsage)
        .values(user_id=user_id, day=day, count=1)
        .on_conflict_do_update(
            index_elements=[DailyUsage.user_id, DailyUsage.day],
            set_={"count": DailyUsage.count + 1},
            where=DailyUsage.count < limit,
        )
        .returning(DailyUsage.count)
    )
    result = await session.execute(stmt)
    row = result.first()
    await session.commit()
    return row[0] if row else None


async def release_daily_message(session: AsyncSession, user_id: int, day: date) -> None:
    """예약한 사용량 1을 되돌린다 (AI 호출이 실패했을 때)."""
    await session.execute(
        update(DailyUsage)
        .where(DailyUsage.user_id == user_id, DailyUsage.day == day, DailyUsage.count > 0)
        .values(count=DailyUsage.count - 1)
    )
    await session.commit()


async def add_messages(
    session: AsyncSession,
    conversation_id: int,
    messages: list[Message],
    *,
    updated_at: datetime,
    title: str | None = None,
) -> bool:
    """대화가 남아 있으면 메시지를 저장하고 True. 그사이 지워졌으면 저장하지 않고 False.

    대화 행을 먼저 고쳐 잠근다. 저장하는 중에 들어온 삭제는 저장이 끝난 뒤에 처리된다.
    title은 바꿀 때만 넘긴다.
    """
    values: dict[str, object] = {"updated_at": updated_at}
    if title is not None:
        values["title"] = title
    found = await session.scalar(
        update(Conversation)
        .where(Conversation.id == conversation_id)
        .values(values)
        .returning(Conversation.id)
    )
    if found is None:
        await session.rollback()
        return False
    session.add_all(messages)
    await session.flush()
    # 커밋한 뒤에 다시 읽으면 그 틈에 지워졌을 수 있어, 커밋하기 전에 읽는다
    for message in messages:
        await session.refresh(message)
    await session.commit()
    return True


def start_daily_usage(session: AsyncSession, user_id: int, day: date, count: int) -> None:
    """새 사용자의 하루 사용량을 count에서 시작한다 (커밋은 부른 쪽이 한다)."""
    session.add(DailyUsage(user_id=user_id, day=day, count=count))


async def delete_user_data(session: AsyncSession, user_id: int, day: date) -> int:
    """회원 탈퇴: 사용자의 메시지·대화·하루 사용량을 지우고, day에 쓴 횟수를 돌려준다.

    커밋은 부른 쪽이 한다.

    PostgreSQL은 FK의 ON DELETE CASCADE로도 지워지지만, 로컬 SQLite는 FK 검사가 꺼져 있어
    직접 지운다.
    """
    await session.execute(delete(Message).where(Message.user_id == user_id))
    await session.execute(delete(Conversation).where(Conversation.user_id == user_id))
    # 읽기와 지우기를 한 번에 해서, 그 사이에 들어온 메시지를 빠뜨리지 않는다
    deleted = await session.execute(
        delete(DailyUsage)
        .where(DailyUsage.user_id == user_id)
        .returning(DailyUsage.day, DailyUsage.count)
    )
    return next((count for used_day, count in deleted if used_day == day), 0)
