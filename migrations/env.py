import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.auth import models as auth_models  # noqa: F401  테이블 등록용
from app.chat import models as chat_models  # noqa: F401  테이블 등록용
from app.core.config import get_settings
from app.core.database import Base
from app.programs import models as programs_models  # noqa: F401  테이블 등록용
from app.programs.navigation import models as navigation_models  # noqa: F401  테이블 등록용
from app.timetable import models as timetable_models  # noqa: F401  테이블 등록용

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 새 models.py를 만들면 위에 import를 추가해야 autogenerate가 그 테이블을 본다.
target_metadata = Base.metadata
# DB 주소는 alembic.ini가 아니라 DATABASE_URL(app/core/config.py)에서 읽는다.
database_url = get_settings().database_url

# 서버 여러 대가 동시에 켜져도 마이그레이션은 한 대씩 실행하게 하는 lock 번호.
# 아무 숫자나 되지만, 바꾸면 이전 버전 서버와 서로 기다리지 않게 된다.
MIGRATION_LOCK_ID = 1234_0001

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = database_url
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        if connection.dialect.name == "postgresql":
            # 먼저 온 서버가 끝날 때까지 기다린다. 트랜잭션이 끝나면 저절로 풀린다.
            connection.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": MIGRATION_LOCK_ID}
            )
        context.run_migrations()


async def run_async_migrations() -> None:
    """In this scenario we need to create an Engine
    and associate a connection with the context.

    """

    connectable = create_async_engine(database_url, poolclass=pool.NullPool)

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""

    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
