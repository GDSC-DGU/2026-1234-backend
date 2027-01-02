"""연강 이동 체크 테스트. 실제 길안내 데이터로 걷는 시간을 잰다.

혜화관 301 → 신공학관 3115: 약 6분, 학술관 205 → 신공학관 3115: 약 9분
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.auth.models import User
from app.core.database import get_session
from app.main import app
from app.programs import service as programs_service
from app.programs.registry import default_registry, load_programs
from app.programs.result_store import MemoryResultStore
from app.programs.schemas import InvokeErrorResponse, InvokeOkResponse, InvokeResponse, ToolContext
from tests.conftest import auth

pytestmark = pytest.mark.anyio

ALICE_EMAIL = "alice@dgu.ac.kr"
ALICE = auth(ALICE_EMAIL)
URL = "/api/v1/timetables/me/transfers"


def course(
    name: str, start: str, end: str, building: str | None, room: str | None, day: str = "MON"
) -> dict[str, Any]:
    return {
        "name": name,
        "day": day,
        "startTime": start,
        "endTime": end,
        "buildingName": building,
        "roomNumber": room,
    }


async def save(client: AsyncClient, *courses: dict[str, Any]) -> None:
    response = await client.put(
        "/api/v1/timetables/me", json={"courses": list(courses)}, headers=ALICE
    )
    assert response.status_code == 200, response.text


async def check(client: AsyncClient, **params: Any) -> dict[str, Any]:
    response = await client.get(URL, params=params, headers=ALICE)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("next_start", "break_minutes", "status"),
    [("10:15", 15, "OK"), ("10:10", 10, "TIGHT"), ("10:05", 5, "LATE")],
)
async def test_status_depends_on_time_left_after_walking(
    client: AsyncClient, next_start: str, break_minutes: int, status: str
) -> None:
    await save(
        client,
        course("국어", "09:00", "10:00", "혜화관", "301"),
        course("코딩", next_start, "12:00", "신공학관", "3115"),
    )

    (transfer,) = (await check(client))["transfers"]

    assert transfer["day"] == "MON"
    assert transfer["fromCourse"]["name"] == "국어"
    assert transfer["toCourse"]["name"] == "코딩"
    assert transfer["breakMinutes"] == break_minutes
    assert 300 < transfer["walkSeconds"] < 400
    assert transfer["status"] == status
    assert transfer["routeError"] is None
    assert transfer["approximate"] is False
    assert "걸어서 약 6분" in transfer["message"]


async def test_only_short_breaks_on_the_same_day(client: AsyncClient) -> None:
    await save(
        client,
        course("월1", "09:00", "10:00", "혜화관", "301"),
        course("월2", "10:31", "11:00", "신공학관", "3115"),  # 31분 쉰다
        course("화1", "11:00", "12:00", "혜화관", "301", day="TUE"),
        course("화2", "12:30", "13:00", "신공학관", "3115", day="TUE"),  # 30분 쉰다
    )

    body = await check(client)

    assert [t["fromCourse"]["name"] for t in body["transfers"]] == ["화1"]


async def test_overlapping_classes_are_not_a_transfer(client: AsyncClient) -> None:
    await save(
        client,
        course("가", "09:00", "10:30", "혜화관", "301"),
        course("나", "10:00", "11:00", "신공학관", "3115"),
        course("다", "10:45", "12:00", "신공학관", "3115"),
    )

    body = await check(client)

    pairs = [(t["fromCourse"]["name"], t["toCourse"]["name"]) for t in body["transfers"]]
    assert pairs == [("가", "다")]  # 가-나, 나-다는 시간이 겹친다


async def test_same_room_needs_no_walking(client: AsyncClient) -> None:
    await save(
        client,
        course("1부", "09:00", "10:00", "혜화관", "301"),
        course("2부", "10:00", "11:00", "혜화관", "301"),
    )

    (transfer,) = (await check(client))["transfers"]

    assert (transfer["walkSeconds"], transfer["status"]) == (0, "OK")


@pytest.mark.parametrize(
    ("first", "second", "error"),
    [
        (("혜화관", "301"), (None, None), "NO_LOCATION"),
        (("신공학관", "5145"), ("신공학관", "6119"), "FLOOR_ROUTE_UNAVAILABLE"),
    ],
)
async def test_unknown_when_walking_time_is_not_available(
    client: AsyncClient,
    first: tuple[str | None, str | None],
    second: tuple[str | None, str | None],
    error: str,
) -> None:
    await save(
        client,
        course("가", "09:00", "10:00", *first),
        course("나", "10:15", "11:00", *second),
    )

    body = await check(client)

    (transfer,) = body["transfers"]
    assert transfer["status"] == "UNKNOWN"
    assert transfer["walkSeconds"] is None
    assert transfer["routeError"] == error
    assert "계산할 수 없" in body["message"]


async def test_building_only_data_is_marked_approximate(client: AsyncClient) -> None:
    await save(
        client,
        course("가", "09:00", "10:00", "혜화관", "301"),
        course("나", "10:15", "11:00", "신공학관", "5145"),  # 5층 데이터가 없어 건물까지만 잰다
    )

    (transfer,) = (await check(client))["transfers"]

    assert transfer["approximate"] is True
    assert "건물까지" in transfer["message"]


async def test_summary_counts_risky_transfers(client: AsyncClient) -> None:
    await save(
        client,
        course("가", "09:00", "10:00", "혜화관", "301"),
        course("나", "10:05", "11:00", "신공학관", "3115"),
        course("다", "11:10", "12:00", "혜화관", "301"),
        course("라", "12:15", "13:00", "혜화관", "301"),
    )

    body = await check(client)

    assert [t["status"] for t in body["transfers"]] == ["LATE", "TIGHT", "OK"]
    assert body["message"] == "연강 3개 중 1개는 늦을 수 있고, 1개는 이동 시간이 빠듯해요."


@pytest.mark.parametrize(
    ("break_end", "message"),
    [
        ("10:05", "연강 1개 중 1개는 늦을 수 있어요."),
        ("10:10", "연강 1개 중 1개는 이동 시간이 빠듯해요."),
    ],
    ids=["late", "tight"],
)
async def test_summary_of_one_risky_transfer(
    client: AsyncClient, break_end: str, message: str
) -> None:
    await save(
        client,
        course("가", "09:00", "10:00", "혜화관", "301"),
        course("나", break_end, "11:00", "신공학관", "3115"),
    )

    assert (await check(client))["message"] == message


async def test_messages_without_transfers(client: AsyncClient) -> None:
    assert (await check(client)) == {"transfers": [], "message": "등록된 시간표가 없습니다."}

    await save(client, course("가", "09:00", "10:00", "혜화관", "301"))

    body = await check(client)
    assert body["transfers"] == []
    assert "연강이 없어요" in body["message"]


async def test_avoid_stairs_is_applied(client: AsyncClient) -> None:
    await save(
        client,
        course("가", "09:00", "10:00", "혜화관", "301"),
        course("나", "10:15", "11:00", "신공학관", "3115"),
    )

    (normal,) = (await check(client))["transfers"]
    (no_stairs,) = (await check(client, avoidStairs=True))["transfers"]

    assert no_stairs["walkSeconds"] != normal["walkSeconds"]


async def test_requires_login(client: AsyncClient) -> None:
    assert (await client.get(URL)).status_code == 401


# ---- 채팅 tool ----


async def invoke(arguments: dict[str, Any], context: ToolContext | None) -> InvokeResponse:
    load_programs()
    store = MemoryResultStore(ttl_seconds=60, max_items=10)
    return await programs_service.invoke_tool(
        default_registry, store, "timetable_check_transfers", arguments, 5, context
    )


@pytest.fixture
async def ctx(client: AsyncClient) -> AsyncIterator[ToolContext]:
    await client.get("/api/v1/timetables/me", headers=ALICE)
    sessions = app.dependency_overrides[get_session]()
    session = await anext(sessions)  # type: ignore[call-overload]
    user = (await session.execute(select(User).where(User.email == ALICE_EMAIL))).scalar_one()
    yield ToolContext(user=user, session=session)
    await sessions.aclose()  # type: ignore[attr-defined]


async def test_tool_filters_by_date_and_has_no_card(client: AsyncClient, ctx: ToolContext) -> None:
    await save(
        client,
        course("월1", "09:00", "10:00", "혜화관", "301"),
        course("월2", "10:10", "11:00", "신공학관", "3115"),
        course("화1", "09:00", "10:00", "혜화관", "301", day="TUE"),
        course("화2", "10:15", "11:00", "신공학관", "3115", day="TUE"),
    )

    week = await invoke({}, ctx)
    tuesday = await invoke({"date": "2026-11-24"}, ctx)

    assert isinstance(week, InvokeOkResponse)
    assert isinstance(tuesday, InvokeOkResponse)
    assert [t["day"] for t in week.llm["transfers"]] == ["월요일", "화요일"]
    (transfer,) = tuesday.llm["transfers"]
    assert transfer["from"] == {"name": "화1", "endTime": "10:00", "placeName": "혜화관 301호"}
    assert transfer["to"]["name"] == "화2"
    assert (transfer["breakMinutes"], transfer["walkMinutes"]) == (15, 6)
    assert transfer["status"] == "OK"
    # 프론트는 모르는 카드를 JSON 그대로 보여 주므로 카드를 만들지 않는다
    assert week.result_id is None


async def test_tool_without_timetable_or_login(ctx: ToolContext) -> None:
    empty = await invoke({}, ctx)
    anonymous = await invoke({}, None)

    assert isinstance(empty, InvokeOkResponse)
    assert "등록된 시간표가 없다" in empty.llm["note"]
    assert isinstance(anonymous, InvokeErrorResponse)
    assert anonymous.error.code == "LOGIN_REQUIRED"
