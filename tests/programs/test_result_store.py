from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.programs.result_store import (
    DbResultStore,
    MemoryResultStore,
    delete_results_for_user,
)


class FakeClock:
    """테스트에서 시간을 직접 움직이기 위한 가짜 시계."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.anyio
async def test_put_then_get_returns_stored_ui() -> None:
    store = MemoryResultStore(ttl_seconds=60, max_items=10, clock=FakeClock())

    result_id = await store.put("demo.hello", {"card": "안녕"})
    stored = await store.get(result_id)

    assert result_id.startswith("r_")
    assert stored is not None
    assert stored.tool_name == "demo.hello"
    assert stored.ui == {"card": "안녕"}


@pytest.mark.anyio
async def test_unknown_id_returns_none() -> None:
    store = MemoryResultStore(ttl_seconds=60, max_items=10)

    assert await store.get("r_unknown") is None


@pytest.mark.anyio
async def test_expired_result_returns_none() -> None:
    clock = FakeClock()
    store = MemoryResultStore(ttl_seconds=60, max_items=10, clock=clock)
    result_id = await store.put("demo.hello", {"card": "안녕"})

    clock.now = 59.9
    assert await store.get(result_id) is not None

    clock.now = 60
    assert await store.get(result_id) is None


@pytest.mark.anyio
async def test_oldest_is_removed_when_full() -> None:
    store = MemoryResultStore(ttl_seconds=60, max_items=2, clock=FakeClock())

    first = await store.put("demo.a", {"n": 1})
    second = await store.put("demo.b", {"n": 2})
    third = await store.put("demo.c", {"n": 3})

    assert await store.get(first) is None
    assert await store.get(second) is not None
    assert await store.get(third) is not None


@pytest.mark.anyio
async def test_expired_results_are_cleaned_on_put() -> None:
    clock = FakeClock()
    store = MemoryResultStore(ttl_seconds=60, max_items=2, clock=clock)
    await store.put("demo.a", {"n": 1})
    await store.put("demo.b", {"n": 2})

    clock.now = 100
    fresh = await store.put("demo.c", {"n": 3})
    newer = await store.put("demo.d", {"n": 4})

    assert await store.get(fresh) is not None
    assert await store.get(newer) is not None


# ---- DB 보관 (운영 기본값) ----


class FakeUtcClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.mark.anyio
async def test_db_store_put_then_get(session: AsyncSession) -> None:
    store = DbResultStore(session, ttl_seconds=60, clock=FakeUtcClock())

    result_id = await store.put("navigation_find_route", {"route": {"steps": []}})
    stored = await store.get(result_id)

    assert result_id.startswith("r_")
    assert stored is not None
    assert (stored.tool_name, stored.ui) == ("navigation_find_route", {"route": {"steps": []}})


@pytest.mark.anyio
async def test_db_store_is_shared_between_store_objects(session: AsyncSession) -> None:
    # 인스턴스가 달라도(여기서는 store 객체가 달라도) 같은 DB면 찾는다
    clock = FakeUtcClock()
    result_id = await DbResultStore(session, ttl_seconds=60, clock=clock).put("t_a", {"a": 1})

    stored = await DbResultStore(session, ttl_seconds=60, clock=clock).get(result_id)

    assert stored is not None and stored.ui == {"a": 1}


@pytest.mark.anyio
async def test_db_store_expires_and_cleans_up(session: AsyncSession) -> None:
    clock = FakeUtcClock()
    store = DbResultStore(session, ttl_seconds=60, clock=clock)
    old_id = await store.put("t_a", {"a": 1})

    clock.now += timedelta(seconds=61)
    assert await store.get(old_id) is None

    await store.put("t_b", {"b": 1})  # 넣을 때 만료된 결과를 지운다
    clock.now -= timedelta(seconds=61)  # 시간을 되돌려도 이미 지워져 있다
    assert await store.get(old_id) is None


@pytest.mark.anyio
async def test_db_store_unknown_id(session: AsyncSession) -> None:
    store = DbResultStore(session, ttl_seconds=60, clock=FakeUtcClock())

    assert await store.get("r_없음") is None


# ---- 카드 소유자 ----


async def make_user(session: AsyncSession, name: str) -> int:
    """결과의 주인은 실제로 있는 사용자여야 한다 (PostgreSQL은 외래 키를 검사한다)."""
    user = User(firebase_uid=f"uid-{name}", email=f"{name}@dgu.ac.kr")
    session.add(user)
    await session.commit()
    return user.id


@pytest.mark.anyio
async def test_memory_store_hides_other_users_result() -> None:
    store = MemoryResultStore(ttl_seconds=60, max_items=10, clock=FakeClock())

    result_id = await store.put("timetable_get_next_course", {"next": "인공지능"}, owner_id=1)

    assert await store.get(result_id, owner_id=1) is not None
    assert await store.get(result_id, owner_id=2) is None
    assert await store.get(result_id) is None  # 사용자를 모르면 남의 결과도 못 본다


@pytest.mark.anyio
async def test_db_store_hides_other_users_result(session: AsyncSession) -> None:
    store = DbResultStore(session, ttl_seconds=60, clock=FakeUtcClock())
    alice, bob = await make_user(session, "alice"), await make_user(session, "bob")

    owned = await store.put("timetable_get_next_course", {"next": "인공지능"}, owner_id=alice)
    public = await store.put("cafeteria_get_menu", {"menu": "제육"})

    stored = await store.get(owned, owner_id=alice)
    assert stored is not None and stored.owner_id == alice
    assert await store.get(owned, owner_id=bob) is None
    assert await store.get(public, owner_id=bob) is not None


@pytest.mark.anyio
async def test_delete_results_for_user(session: AsyncSession) -> None:
    store = DbResultStore(session, ttl_seconds=60, clock=FakeUtcClock())
    alice, bob = await make_user(session, "alice"), await make_user(session, "bob")
    alice_result = await store.put("t_a", {"a": 1}, owner_id=alice)
    bob_result = await store.put("t_b", {"b": 1}, owner_id=bob)
    public = await store.put("t_c", {"c": 1})

    await delete_results_for_user(session, alice)
    await session.commit()

    assert await store.get(alice_result, owner_id=alice) is None
    assert await store.get(bob_result, owner_id=bob) is not None
    assert await store.get(public) is not None
