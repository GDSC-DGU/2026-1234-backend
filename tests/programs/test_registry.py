import asyncio

import pytest
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.models import User
from app.core.database import Base
from app.programs import service
from app.programs.registry import ToolRegistry, load_programs
from app.programs.result_store import MemoryResultStore
from app.programs.schemas import InvokeErrorResponse, InvokeOkResponse, ToolContext, ToolOk


class HelloInput(BaseModel):
    name: str = Field(description="인사할 사람 이름")


async def hello(args: HelloInput) -> ToolOk:
    return ToolOk(llm={"greeting": f"안녕, {args.name}"})


def test_decorator_registers_tool_and_returns_original_function() -> None:
    registry = ToolRegistry()

    decorated = registry.tool(name="demo_hello", description="인사한다")(hello)

    assert decorated is hello
    registered = registry.get("demo_hello")
    assert registered is not None
    assert registered.description == "인사한다"
    assert registered.input_model is HelloInput
    assert registered.timeout is None


def test_input_schema_comes_from_pydantic_model() -> None:
    registry = ToolRegistry()
    registry.register("demo_hello", "인사한다", hello)

    schema = registry.get("demo_hello").input_schema()  # type: ignore[union-attr]

    assert schema["type"] == "object"
    assert schema["required"] == ["name"]
    assert schema["properties"]["name"]["description"] == "인사할 사람 이름"


def test_all_returns_tools_in_registration_order() -> None:
    registry = ToolRegistry()
    registry.register("demo_b", "b", hello)
    registry.register("demo_a", "a", hello)

    assert [t.name for t in registry.all()] == ["demo_b", "demo_a"]


@pytest.mark.parametrize(
    "name",
    [
        "hello",
        "demo.hello",
        "Demo_hello",
        "1demo_hello",
        "demo_",
        "demo__hello",
        "",
        "a_" + "b" * 63,
    ],
)
def test_invalid_name_is_rejected(name: str) -> None:
    registry = ToolRegistry()

    with pytest.raises(ValueError):
        registry.register(name, "설명", hello)


def test_duplicate_name_is_rejected() -> None:
    registry = ToolRegistry()
    registry.register("demo_hello", "인사한다", hello)

    with pytest.raises(ValueError):
        registry.register("demo_hello", "또 인사한다", hello)


def test_sync_function_is_rejected() -> None:
    registry = ToolRegistry()

    def sync_tool(args: HelloInput) -> ToolOk:
        return ToolOk(llm={})

    with pytest.raises(TypeError):
        registry.register("demo_sync", "동기 함수", sync_tool)  # type: ignore[arg-type]


def test_function_without_model_hint_is_rejected() -> None:
    registry = ToolRegistry()

    async def no_hint(args) -> ToolOk:  # type: ignore[no-untyped-def]
        return ToolOk(llm={})

    async def dict_hint(args: dict) -> ToolOk:
        return ToolOk(llm={})

    with pytest.raises(TypeError):
        registry.register("demo_no_hint", "힌트 없음", no_hint)
    with pytest.raises(TypeError):
        registry.register("demo_dict_hint", "dict 힌트", dict_hint)


async def hello_with_context(args: HelloInput, ctx: ToolContext) -> ToolOk:
    return ToolOk(llm={"greeting": f"안녕, {args.name}", "hasSession": ctx.session is not None})


def test_tool_can_ask_for_context() -> None:
    registry = ToolRegistry()
    registry.register("demo_hello", "인사한다", hello)
    registry.register("demo_ctx", "문맥 받기", hello_with_context)

    assert registry.get("demo_hello").wants_context is False  # type: ignore[union-attr]
    registered = registry.get("demo_ctx")
    assert registered is not None and registered.wants_context is True
    assert registered.input_model is HelloInput  # 입력 스키마는 첫 번째 인자에서만 만든다


def test_function_with_three_arguments_is_rejected() -> None:
    registry = ToolRegistry()

    async def three_args(args: HelloInput, ctx: ToolContext, extra: int) -> ToolOk:
        return ToolOk(llm={})

    with pytest.raises(TypeError):
        registry.register("demo_three", "인자 세 개", three_args)


@pytest.mark.anyio
async def test_invoke_passes_context_only_to_tools_that_want_it() -> None:
    registry = ToolRegistry()
    registry.register("demo_hello", "인사한다", hello)
    registry.register("demo_ctx", "문맥 받기", hello_with_context)
    store = MemoryResultStore(ttl_seconds=60, max_items=10)
    context = ToolContext(session=object())  # type: ignore[arg-type]  # 들어왔는지만 본다

    plain = await service.invoke_tool(registry, store, "demo_hello", {"name": "a"}, 5, context)
    given = await service.invoke_tool(registry, store, "demo_ctx", {"name": "a"}, 5, context)
    missing = await service.invoke_tool(registry, store, "demo_ctx", {"name": "a"}, 5)

    assert isinstance(plain, InvokeOkResponse) and plain.llm == {"greeting": "안녕, a"}
    assert isinstance(given, InvokeOkResponse) and given.llm["hasSession"] is True
    # 문맥 없이 부르면(AI 서비스 경로) 빈 ToolContext가 들어간다
    assert isinstance(missing, InvokeOkResponse) and missing.llm["hasSession"] is False


def test_function_with_two_arguments_is_rejected() -> None:
    registry = ToolRegistry()

    async def two_args(args: HelloInput, extra: HelloInput) -> ToolOk:
        return ToolOk(llm={})

    with pytest.raises(TypeError):
        registry.register("demo_two", "인자 두 개", two_args)  # type: ignore[arg-type]


def test_load_programs_fails_loudly_on_typo() -> None:
    with pytest.raises(ModuleNotFoundError):
        load_programs(["app.programs.no_such_program.tools"])


def test_skills_list_hides_tools_that_need_user_or_location() -> None:
    # skills API로는 누가 어디서 물었는지 몰라 항상 실패하므로 목록에서 뺀다.
    # 문맥을 받기만 하고 없어도 동작하는 tool(navigation_find_route)은 그대로 보여 준다.
    registry = ToolRegistry()
    registry.register("demo_hello", "인사한다", hello)
    registry.register("demo_ctx", "문맥 받기", hello_with_context)
    registry.tool("demo_user", "로그인 필요", requires_user=True)(hello_with_context)
    registry.tool("demo_place", "위치 필요", requires_location=True)(hello_with_context)

    assert [t.name for t in service.list_tools(registry)] == ["demo_hello", "demo_ctx"]


async def add_duplicate_user(args: HelloInput, ctx: ToolContext) -> ToolOk:
    ctx.session.add(User(firebase_uid="uid-dup", email="dup@dgu.ac.kr"))  # type: ignore[union-attr]
    await ctx.session.flush()  # type: ignore[union-attr]  # 중복이라 IntegrityError
    return ToolOk(llm={})


async def slow_writer(args: HelloInput, ctx: ToolContext) -> ToolOk:
    ctx.session.add(User(firebase_uid="uid-slow", email="slow@dgu.ac.kr"))  # type: ignore[union-attr]
    await ctx.session.flush()  # type: ignore[union-attr]
    await asyncio.sleep(1)
    return ToolOk(llm={})


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "code"), [(add_duplicate_user, "TOOL_FAILED"), (slow_writer, "TOOL_TIMEOUT")]
)
async def test_failed_context_tool_leaves_chat_session_usable(tool: object, code: str) -> None:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    registry = ToolRegistry()
    registry.register("demo_ctx", "문맥 쓰기", tool)  # type: ignore[arg-type]
    store = MemoryResultStore(ttl_seconds=60, max_items=10)

    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        owner = User(firebase_uid="uid-dup", email="owner@dgu.ac.kr")
        session.add(owner)
        await session.flush()
        context = ToolContext(user=owner, session=session)

        result = await service.invoke_tool(registry, store, "demo_ctx", {"name": "a"}, 0.2, context)

        assert isinstance(result, InvokeErrorResponse) and result.error.code == code
        # tool 작업만 되돌아가고, 채팅이 하던 작업(owner)은 남아 이어서 저장할 수 있다
        session.add(User(firebase_uid="uid-after", email="after@dgu.ac.kr"))
        await session.commit()
        emails = set(await session.scalars(select(User.email)))
        assert emails == {"owner@dgu.ac.kr", "after@dgu.ac.kr"}
        assert await session.scalar(select(func.count()).select_from(User)) == 2
    await engine.dispose()
