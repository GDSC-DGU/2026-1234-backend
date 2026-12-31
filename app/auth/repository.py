from collections.abc import Sequence

from sqlalchemy import delete as sql_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User, UserSettings


async def get_by_firebase_uid(session: AsyncSession, firebase_uid: str) -> User | None:
    result = await session.execute(select(User).where(User.firebase_uid == firebase_uid))
    return result.scalar_one_or_none()


async def add(session: AsyncSession, user: User) -> User:
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def save(session: AsyncSession, user: User) -> User:
    await session.commit()
    await session.refresh(user)
    return user


async def list_all(session: AsyncSession) -> Sequence[User]:
    result = await session.execute(select(User).order_by(User.id))
    return result.scalars().all()


async def delete(session: AsyncSession, user: User) -> None:
    """사용자 행을 지운다 (커밋은 부른 쪽이 한다)."""
    await session.delete(user)


async def get_settings(session: AsyncSession, user_id: int) -> UserSettings | None:
    return await session.get(UserSettings, user_id)


async def save_settings(session: AsyncSession, settings: UserSettings) -> UserSettings:
    session.add(settings)
    await session.commit()
    return settings


async def delete_settings(session: AsyncSession, user_id: int) -> None:
    """화면 설정을 지운다 (커밋은 부른 쪽이 한다)."""
    await session.execute(sql_delete(UserSettings).where(UserSettings.user_id == user_id))
