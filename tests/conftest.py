import os
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from typing import Annotated
from uuid import uuid4

import pytest
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from app.auth.dependencies import bearer_scheme, get_identity
from app.auth.firebase import FirebaseIdentity
from app.common.exceptions import UnauthorizedException
from app.common.time import utc_now
from app.core.config import Settings, get_settings
from app.core.database import Base, get_session
from app.main import app

ADMIN_EMAIL = "admin@dgu.ac.kr"

# 비어 있으면 메모리 SQLite로 테스트한다. PostgreSQL로 테스트할 때만 셸이나 CI에서 준다.
# DATABASE_URL은 실제 DB일 수 있어서 테스트에 쓰지 않는다.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")


def pytest_report_header() -> str:
    return f"test db: {'PostgreSQL' if TEST_DATABASE_URL else 'SQLite'}"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def fake_identity(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> FirebaseIdentity:
    """테스트용 토큰 검증: 토큰 값이 곧 이메일이다. 예: `Bearer alice@dgu.ac.kr`"""
    if credentials is None:
        raise UnauthorizedException()
    email = credentials.credentials
    return FirebaseIdentity(
        uid=f"uid-{email}",
        email=email,
        name=email.split("@")[0],
        picture_url=None,
        # 방금 로그인한 것으로 본다. 1초를 더해 직전에 탈퇴한 시각과 절대 같아지지 않게 한다.
        auth_time=utc_now() + timedelta(seconds=1),
    )


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="sqlite+aiosqlite://", admin_emails=[ADMIN_EMAIL])


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """빈 테이블만 있는 테스트 DB. 테스트 엔진은 여기서만 만든다."""
    if not TEST_DATABASE_URL:
        sqlite = create_async_engine(
            "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        async with sqlite.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield sqlite
        await sqlite.dispose()
        return

    # 테스트마다 새 스키마를 만들고 끝나면 그 스키마만 지운다. 원래 있던 테이블은 건드리지 않는다.
    schema = f"test_{uuid4().hex}"
    postgres = create_async_engine(
        TEST_DATABASE_URL,
        connect_args={"server_settings": {"search_path": schema}},
        poolclass=NullPool,
    )
    async with postgres.begin() as conn:
        await conn.execute(CreateSchema(schema))
    try:
        async with postgres.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield postgres
    finally:
        async with postgres.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session


@pytest.fixture
async def client(settings: Settings, engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    overrides: dict[Callable[..., object], Callable[..., object]] = {
        get_session: override_session,
        get_identity: fake_identity,
        get_settings: lambda: settings,
    }
    app.dependency_overrides.update(overrides)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


def auth(email: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {email}"}
