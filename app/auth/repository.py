import hashlib
from collections.abc import Sequence
from datetime import date, datetime

from sqlalchemy import delete as sql_delete
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User, UserSettings, WithdrawnAccount


async def get_by_firebase_uid(session: AsyncSession, firebase_uid: str) -> User | None:
    result = await session.execute(select(User).where(User.firebase_uid == firebase_uid))
    return result.scalar_one_or_none()


async def add(session: AsyncSession, user: User) -> None:
    """사용자 행을 넣고 id를 받는다 (커밋은 부른 쪽이 한다)."""
    session.add(user)
    await session.flush()


async def save(session: AsyncSession, user: User) -> User:
    await session.commit()
    await session.refresh(user)
    return user


async def list_all(
    session: AsyncSession, *, limit: int | None = None, offset: int = 0
) -> Sequence[User]:
    """가입 순서대로 offset명을 건너뛰고 limit명. limit이 없으면 나머지 전부."""
    result = await session.execute(select(User).order_by(User.id).limit(limit).offset(offset))
    return result.scalars().all()


async def delete(session: AsyncSession, user_id: int) -> None:
    """사용자 행을 지운다. 겹친 탈퇴 요청이 먼저 지웠어도 괜찮다 (커밋은 부른 쪽이 한다)."""
    await session.execute(sql_delete(User).where(User.id == user_id))


async def get_settings(session: AsyncSession, user_id: int) -> UserSettings | None:
    return await session.get(UserSettings, user_id)


async def save_settings(session: AsyncSession, settings: UserSettings) -> UserSettings:
    session.add(settings)
    await session.commit()
    return settings


async def delete_settings(session: AsyncSession, user_id: int) -> None:
    """화면 설정을 지운다 (커밋은 부른 쪽이 한다)."""
    await session.execute(sql_delete(UserSettings).where(UserSettings.user_id == user_id))


def _uid_hash(firebase_uid: str) -> str:
    return hashlib.sha256(firebase_uid.encode()).hexdigest()


async def get_withdrawn(session: AsyncSession, firebase_uid: str) -> WithdrawnAccount | None:
    return await session.get(WithdrawnAccount, _uid_hash(firebase_uid))


async def add_withdrawn(
    session: AsyncSession, firebase_uid: str, *, withdrawn_at: datetime, day: date, used: int
) -> None:
    """탈퇴 기록을 남긴다 (커밋은 부른 쪽이 한다).

    탈퇴 요청 두 개가 겹치면 먼저 끝난 쪽의 기록을 둔다. 나중 요청은 이미 지워진 사용량을
    0으로 읽으므로 덮어쓰면 안 된다.
    """
    is_postgresql = session.get_bind().dialect.name == "postgresql"
    insert = postgresql_insert if is_postgresql else sqlite_insert
    await session.execute(
        insert(WithdrawnAccount)
        .values(uid_hash=_uid_hash(firebase_uid), withdrawn_at=withdrawn_at, day=day, used=used)
        .on_conflict_do_nothing(index_elements=[WithdrawnAccount.uid_hash])
    )


async def delete_withdrawn(session: AsyncSession, firebase_uid: str) -> None:
    """탈퇴 기록을 지운다 (커밋은 부른 쪽이 한다)."""
    await session.execute(
        sql_delete(WithdrawnAccount).where(WithdrawnAccount.uid_hash == _uid_hash(firebase_uid))
    )


async def delete_withdrawn_before(session: AsyncSession, before: datetime) -> None:
    """오래된 탈퇴 기록을 지운다 (커밋은 부른 쪽이 한다)."""
    await session.execute(
        sql_delete(WithdrawnAccount).where(WithdrawnAccount.withdrawn_at < before)
    )
