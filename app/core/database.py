from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


# Neon처럼 쉬는 연결을 먼저 끊는 DB가 있다.
# 그래서 쓰기 전에 연결을 확인하고(pre_ping), 5분 지난 연결은 새로 맺는다(recycle).
engine = create_async_engine(get_settings().database_url, pool_pre_ping=True, pool_recycle=300)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
