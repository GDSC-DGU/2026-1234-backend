"""마이그레이션 동시 실행 테스트. PostgreSQL에서만 돈다 (TEST_DATABASE_URL을 줄 때)."""

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
ROOT = Path(__file__).resolve().parent.parent

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL이 없음 (PostgreSQL 전용)"),
]


@pytest.fixture
async def empty_database() -> AsyncIterator[str]:
    """테스트 전용 빈 DB를 만들고 끝나면 그 DB만 지운다."""
    name = f"test_migration_{uuid4().hex}"
    admin = create_async_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with admin.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
    try:
        url = make_url(TEST_DATABASE_URL).set(database=name)
        yield url.render_as_string(hide_password=False)
    finally:
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))


async def upgrade(database_url: str) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        *("-m", "alembic", "upgrade", "head"),
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": database_url},
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await process.communicate()
    return process.returncode, stderr.decode(errors="replace")


async def test_servers_starting_together_can_all_migrate(empty_database: str) -> None:
    # Cloud Run이 서버 여러 대를 동시에 켜면 모두 `alembic upgrade head`를 실행한다
    results = await asyncio.gather(*(upgrade(empty_database) for _ in range(3)))

    errors = [stderr[-500:] for code, stderr in results if code != 0]
    assert errors == []
    engine = create_async_engine(empty_database, poolclass=NullPool)
    async with engine.connect() as conn:
        versions = (await conn.scalars(text("SELECT version_num FROM alembic_version"))).all()
        await conn.execute(text("SELECT id FROM users"))  # 테이블이 실제로 남아 있다
    assert versions == ScriptDirectory(str(ROOT / "migrations")).get_heads()
